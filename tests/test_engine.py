"""Engine behaviour: detect_profile, counting and profile management."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from conftest import curve

pytest.importorskip("homeassistant")

from custom_components.coffee_brew_detector.engine import (
    DEFAULT_TIMEOUT_S,
    DRINK_EVENT,
    PHASE_RECORDING,
    PHASE_WAITING_FOR_IDLE,
    PHASE_WAITING_FOR_WAVE,
    RECORD_PROFILE_EVENT,
    CoffeeEngine,
)

IDLE = 2.0
CUP = ((20, 1300), (4, 2), (25, 1250))


class Executor:
    """Stands in for Home Assistant's executor: runs each job at once and records what ran."""

    def __init__(self) -> None:
        self.jobs: list[str] = []

    async def __call__(self, target, *args):
        self.jobs.append(target.__name__)
        return target(*args)


def run_now(_hass, coro, _name, eager_start=True):
    """Stands in for entry.async_create_background_task: the fake executor never waits, so this finishes."""
    try:
        coro.send(None)
    except StopIteration:
        return
    raise AssertionError("the background task waited")


@pytest.fixture
def engine() -> CoffeeEngine:
    entry = MagicMock()
    entry.data = {"power_entity": "sensor.coffee_power"}
    entry.options = {}
    entry.entry_id = "entry1"
    entry.async_create_background_task = run_now
    hass = MagicMock()
    hass.async_add_executor_job = Executor()
    e = CoffeeEngine(hass, entry)
    e._save = lambda: None
    return e


def feed(engine: CoffeeEngine, samples) -> float:
    for ts, watts in samples:
        engine.sample(ts, watts)
    return samples[-1][0] + 0.5


def events(engine: CoffeeEngine, event_type: str) -> list[dict]:
    return [c.args[1] for c in engine.hass.bus.async_fire.call_args_list if c.args[0] == event_type]


def test_record_profile_learns_the_next_wave_and_stops(engine):
    engine.record_profile("Cup", brewing=True)
    assert engine.learning.phase == PHASE_WAITING_FOR_IDLE

    t = feed(engine, curve((6, IDLE)))
    assert engine.learning.phase == PHASE_WAITING_FOR_WAVE
    assert engine.idle_max_w == IDLE

    t = feed(engine, curve(*CUP, start=t))
    assert engine.learning.phase == PHASE_RECORDING

    feed(engine, curve((35, IDLE), start=t))
    assert engine.learning is None
    assert engine.profiles["Cup"].brewing is True
    assert len(engine.profiles["Cup"].examples) == 1
    assert engine.counts_total == {"Cup": 1}
    (saved,) = events(engine, RECORD_PROFILE_EVENT)
    assert saved["result"] == "saved"
    assert saved["features"]["peaks"] == 2
    assert engine.profiles["Cup"].examples[0]["curve"][0] == [0.0, 1300.0]
    assert len(events(engine, DRINK_EVENT)) == 1


def test_record_profile_waits_for_a_running_wave_to_end(engine):
    t = feed(engine, curve((10, 1300)))
    engine.record_profile("Cup", brewing=True)
    t = feed(engine, curve((10, IDLE), start=t))
    assert engine.learning.phase == PHASE_WAITING_FOR_IDLE
    feed(engine, curve((30, IDLE), start=t))
    assert engine.learning.phase == PHASE_WAITING_FOR_WAVE
    assert "Cup" not in engine.profiles


def test_record_profile_times_out_without_a_wave(engine):
    engine.record_profile("Espresso", brewing=True)
    t = feed(engine, curve((6, IDLE)))
    engine._check_timeout(t + DEFAULT_TIMEOUT_S - 5)
    assert engine.learning is not None
    engine._check_timeout(t + DEFAULT_TIMEOUT_S)
    assert engine.learning is None
    (ev,) = events(engine, RECORD_PROFILE_EVENT)
    assert ev["result"] == "timeout"
    assert "Espresso" not in engine.profiles


def test_existing_profile_gets_another_example(engine):
    for _ in range(2):
        engine.record_profile("Cup", brewing=True)
        t = feed(engine, curve((6, IDLE), start=engine.waves[-1]["ended"] + 60 if engine.waves else 1e6))
        t = feed(engine, curve(*CUP, start=t))
        feed(engine, curve((35, IDLE), start=t))
    assert len(engine.profiles["Cup"].examples) == 2
    assert engine.counts_total["Cup"] == 2


def test_cancel_record_profile(engine):
    assert engine.cancel_record_profile() is False
    engine.record_profile("Cup", brewing=True)
    assert engine.cancel_record_profile() is True
    assert engine.learning is None
    assert events(engine, RECORD_PROFILE_EVENT)[0]["result"] == "cancelled"


def test_learned_profile_is_counted_later(engine):
    engine.record_profile("Cup", brewing=True)
    t = feed(engine, curve((6, IDLE)))
    t = feed(engine, curve(*CUP, start=t))
    t = feed(engine, curve((200, IDLE), start=t))
    t = feed(engine, curve(*CUP, start=t))
    feed(engine, curve((35, IDLE), start=t))
    assert engine.counts_total["Cup"] == 2
    assert engine.last_wave.source == "auto"


def test_set_count(engine):
    engine.counts_total["Cup"] = 5
    assert engine.set_count("Cup", 3) == {"profile": "Cup", "previous": 5, "count": 3}
    assert engine.set_count("Unknown", 1) is None


def test_delete_profile_removes_the_counter(engine):
    removed = []
    engine.add_profile_removed_listener(removed.append)
    engine.record_profile("Cup", brewing=True)
    t = feed(engine, curve((6, IDLE)))
    t = feed(engine, curve(*CUP, start=t))
    feed(engine, curve((35, IDLE), start=t))
    assert engine.delete_profile("Cup") is True
    assert "Cup" not in engine.profiles
    assert "Cup" not in engine.counts_total
    assert removed == ["Cup"]
    assert engine.delete_profile("Cup") is False


def test_delete_profile_can_keep_the_counter(engine):
    removed = []
    engine.add_profile_removed_listener(removed.append)
    engine.counts_total["Cup"] = 4
    engine.profiles["Cup"] = MagicMock(examples=[], longest_valley_s=0)
    assert engine.delete_profile("Cup", keep_counter=True) is True
    assert engine.counts_total["Cup"] == 4
    assert removed == []


def test_pausing_detection_cancels_record_profile(engine):
    engine.record_profile("Cup", brewing=True)
    engine.set_detecting(False)
    assert engine.learning is None
    assert events(engine, RECORD_PROFILE_EVENT)[0]["result"] == "cancelled"


async def test_old_examples_are_capped_on_load(engine):
    async def load():
        return {"profiles": {"Power up": {"drink": False, "examples": [{"peak_w": 1797.6, "since_prev_s": 600}]}}}

    engine._store.async_load = load
    engine.entry.async_on_unload = MagicMock()
    with (
        patch("custom_components.coffee_brew_detector.engine.async_track_time_interval"),
        patch("custom_components.coffee_brew_detector.engine.async_track_state_change_event"),
    ):
        await engine.async_start()
    assert engine.profiles["Power up"].examples[0]["since_prev_s"] == 300


def learn_cup(engine, start=1_000_000.0, **options):
    engine.record_profile("Cup", brewing=True, **options)
    t = feed(engine, curve((6, IDLE), start=start))
    t = feed(engine, curve(*CUP, start=t))
    return feed(engine, curve((70, IDLE), start=t))


def test_custom_timeout(engine):
    engine.record_profile("Cup", brewing=True, timeout_s=10)
    t = feed(engine, curve((6, IDLE)))
    engine._check_timeout(t + 10)
    assert events(engine, RECORD_PROFILE_EVENT)[0]["result"] == "timeout"


def test_settle_time_keeps_a_long_pause_in_one_wave(engine):
    engine.record_profile("Long", brewing=False, settle_s=60)
    t = feed(engine, curve((6, IDLE)))
    t = feed(engine, curve((10, 1200), (45, IDLE), (10, 1200), start=t))
    assert engine.learning.phase == PHASE_RECORDING  # 45 s pause did not end the wave
    feed(engine, curve((65, IDLE), start=t))
    assert engine.learning is None
    assert engine.profiles["Long"].settle_s == 60
    assert engine.profiles["Long"].examples[0]["peaks"] == 2
    assert engine.detector.quiet_s == 60  # kept for normal detection


def test_min_power_skips_small_waves_while_learning(engine):
    engine.record_profile("Cup", brewing=True, min_power_w=100)
    t = feed(engine, curve((6, IDLE)))
    t = feed(engine, curve((2, 8), (35, IDLE), start=t))  # blip: ignored
    assert engine.learning.phase == PHASE_WAITING_FOR_WAVE
    t = feed(engine, curve(*CUP, start=t))
    feed(engine, curve((35, IDLE), start=t))
    assert engine.profiles["Cup"].min_power_w == 100
    assert engine.profiles["Cup"].examples[0]["peak_w"] == 1300


def test_export_then_import_on_another_engine(engine):
    learn_cup(engine, min_power_w=50)
    data = engine.export_profile("Cup")
    assert data["format"] == "coffee_brew_detector.profile"
    assert engine.export_profile("Nope") is None

    entry = MagicMock()
    entry.data, entry.options, entry.entry_id = {"power_entity": "sensor.p2"}, {}, "entry2"
    other = CoffeeEngine(MagicMock(), entry)
    other._save = lambda: None
    added = []
    other.add_profile_listener(added.append)
    assert other.import_profile(data) == {"profile": "Cup", "created": True, "examples": 1}
    assert added == ["Cup"]
    assert other.export_profile("Cup") == data


def test_import_adds_or_replaces_examples(engine):
    learn_cup(engine)
    data = engine.export_profile("Cup")
    assert engine.import_profile(data)["examples"] == 2
    assert engine.import_profile(data, replace=True)["examples"] == 1
    assert engine.import_profile(data, name="Cup kitchen")["created"] is True


def test_import_rejects_bad_data(engine):
    with pytest.raises(ValueError, match="format"):
        engine.import_profile({"name": "x"})


def test_status_sensor(engine):
    from custom_components.coffee_brew_detector.sensor import StatusSensor

    status = StatusSensor(engine, "status")
    assert status.native_value == "idle"
    t = feed(engine, curve(*CUP))
    assert status.native_value == "detecting"
    feed(engine, curve((35, IDLE), start=t))
    assert status.native_value == "idle"
    engine.record_profile("Cup", brewing=True)
    assert status.native_value == "waiting_for_idle"
    assert status.extra_state_attributes["recording_step"] == "waiting_for_idle"
    engine.set_detecting(False)
    assert status.native_value == "paused"


def _with_cup(engine) -> float:
    """Record a Cup profile and return the time after it."""
    engine.record_profile("Cup", brewing=True)
    t = feed(engine, curve((6, IDLE)))
    t = feed(engine, curve(*CUP, start=t))
    return feed(engine, curve((35, IDLE), start=t))


def tick(engine, t):
    """Run the 1 s timer at time t (it checks the wave in progress)."""
    with patch("custom_components.coffee_brew_detector.engine.time.time", return_value=t):
        engine._async_tick(None)


def test_profile_sensor_keeps_the_last_profile_and_names_it_early(engine):
    from custom_components.coffee_brew_detector.sensor import ProfileSensor

    sensor = ProfileSensor(engine, "profile")
    assert sensor.native_value is None
    t = _with_cup(engine)
    assert sensor.native_value == "Cup"
    engine.current_profile = "Power up"  # pretend something else came last
    t = feed(engine, curve((300, IDLE), start=t))
    named_at = None
    for ts, watts in curve(*CUP, start=t):
        engine.sample(ts, watts)
        tick(engine, ts)
        if named_at is None and engine.current_profile == "Cup":
            named_at = ts - t
    assert named_at is not None and named_at < 49  # named while the wave was still running
    feed(engine, curve((35, IDLE), start=t + 49))
    assert sensor.native_value == "Cup"
    t = feed(engine, curve((300, IDLE), start=t + 90))
    feed(engine, curve((20, 300), (35, IDLE), start=t))  # an unknown wave
    assert sensor.native_value == "Cup"  # keeps showing the last recognised profile


def test_double_counts_into_cup(engine):
    _with_cup(engine)
    engine.record_profile("Double cup", brewing=True, counters={"Cup": 2})
    t = feed(engine, curve((6, IDLE), start=2e6))
    t = feed(engine, curve((20, 1300), (4, 2), (50, 1250), start=t))
    feed(engine, curve((35, IDLE), start=t))
    assert engine.counts_total == {"Cup": 3}  # 1 cup + 1 double cup counted as 2
    assert engine.counter_names() == {"Cup"}
    drink = events(engine, DRINK_EVENT)[-1]
    assert (drink["profile"], drink["counter"], drink["added"], drink["count"]) == ("Double cup", "Cup", 2, 3)


def test_deleting_a_profile_keeps_a_counter_another_profile_uses(engine):
    removed = []
    engine.add_profile_removed_listener(removed.append)
    _with_cup(engine)
    engine.record_profile("Double cup", brewing=True, counters={"Cup": 2})
    t = feed(engine, curve((6, IDLE), start=2e6))
    t = feed(engine, curve((20, 1300), (4, 2), (50, 1250), start=t))
    feed(engine, curve((35, IDLE), start=t))
    assert engine.delete_profile("Double cup") is True
    assert removed == []
    assert engine.counts_total["Cup"] == 3


@pytest.mark.parametrize(("task", "interval"), [("filter", 60), ("descale", 90)])
async def test_maintenance_entities(engine, task, interval):
    from datetime import date, timedelta

    from homeassistant.util import dt as dt_util

    from custom_components.coffee_brew_detector.binary_sensor import OverdueSensor
    from custom_components.coffee_brew_detector.button import MarkDoneButton
    from custom_components.coffee_brew_detector.number import IntervalNumber
    from custom_components.coffee_brew_detector.sensor import TaskDateSensor

    last, due = TaskDateSensor(engine, task, "last_done"), TaskDateSensor(engine, task, "due")
    overdue, every = OverdueSensor(engine, task), IntervalNumber(engine, task)
    assert last.unique_id.endswith(f"_{task}_last_done") and overdue.unique_id.endswith(f"_{task}_overdue")
    assert last.native_value is None and due.native_value is None and not overdue.is_on
    assert every.native_value == interval

    result = engine.mark_done(task, date(2020, 10, 2))
    assert result == {
        "task": task,
        "last_done": "2020-10-02",
        "due": (date(2020, 10, 2) + timedelta(days=interval)).isoformat(),
    }
    assert overdue.is_on  # long past
    await every.async_set_native_value(10_000)
    assert not overdue.is_on

    await MarkDoneButton(engine, task).async_press()
    assert last.native_value == dt_util.now().date()
    assert due.native_value == dt_util.now().date() + timedelta(days=10_000)


def test_tasks_are_independent(engine):
    from datetime import date

    engine.mark_done("filter", date(2026, 10, 2))
    assert engine.tasks["descale"].last_done is None


def test_drinks_do_not_change_maintenance(engine):
    _with_cup(engine)
    assert all(t.last_done is None for t in engine.tasks.values())


def test_brewing_is_on_during_a_drink_and_off_after(engine):
    from custom_components.coffee_brew_detector.binary_sensor import BrewingSensor

    sensor = BrewingSensor(engine, "brewing")
    t = _with_cup(engine)  # learns a Cup profile; recording never turns brewing on
    assert not sensor.is_on
    t = feed(engine, curve((300, IDLE), start=t))
    seen_on = False
    for ts, watts in curve(*CUP, start=t):
        engine.sample(ts, watts)
        tick(engine, ts)
        seen_on = seen_on or sensor.is_on
    assert seen_on
    feed(engine, curve((35, IDLE), start=t + 49))
    assert not sensor.is_on


def test_brewing_stays_off_for_a_non_drink(engine):
    engine.record_profile("Power up", brewing=False)
    t = feed(engine, curve((6, IDLE)))
    t = feed(engine, curve((15, 1800), start=t))
    t = feed(engine, curve((35, IDLE), start=t))
    t = feed(engine, curve((300, IDLE), start=t))
    assert "Power up" in engine.profiles  # learned, so the second run below is matched to it
    for ts, watts in curve((15, 1800), start=t):
        engine.sample(ts, watts)
        tick(engine, ts)
        assert engine.detector.active
        assert not engine.brewing


def test_brewing_goes_off_soon_after_the_machine_is_idle(engine):
    from custom_components.coffee_brew_detector.engine import BREWING_IDLE_OFF_S

    t = _with_cup(engine)
    t = feed(engine, curve((300, IDLE), start=t))
    on_after_dip = False
    for ts, watts in curve(*CUP, start=t):  # 20 s brew, 4 s dip, 25 s brew
        engine.sample(ts, watts)
        tick(engine, ts)
        if ts - t > 26:  # after the dip
            on_after_dip = on_after_dip or engine.brewing
    assert on_after_dip  # the 4 s dip inside the cup did not end it
    assert engine.brewing
    t += 49
    off_at = None
    for ts, watts in curve((35, IDLE), start=t):
        engine.sample(ts, watts)
        tick(engine, ts)
        if off_at is None and not engine.brewing:
            off_at = ts - t
    assert off_at is not None and off_at <= BREWING_IDLE_OFF_S + 1  # well before the 30 s that end the wave


def _real_profiles():
    import test_detector

    return test_detector._all_profiles(), test_detector.REAL


def test_a_merged_power_up_and_cup_count_one_each(engine):
    profiles, real = _real_profiles()
    engine.profiles = profiles
    engine._retune()
    start = 1_000_000.0
    t = feed(engine, curve((10, IDLE), start=start))
    for sec, watts in real["power_up_then_cup"]:
        engine.sample(t + sec, watts)
    feed(engine, curve((35, IDLE), start=t + 131))
    assert engine.counts_total == {"Power up": 1, "Cup": 1}
    assert engine.current_profile == "Cup"
    assert [w["profile"] for w in engine.waves[-2:]] == ["Power up", "Cup"]
    assert [e["profile"] for e in events(engine, DRINK_EVENT)] == ["Cup"]


def test_recent_profile_goes_back_when_the_early_guess_does_not_hold(engine):
    t = _with_cup(engine)
    engine.current_profile = "Power up"
    t = feed(engine, curve((300, IDLE), start=t))
    named = False
    for ts, watts in curve(*CUP, (60, 1250), start=t):  # starts like a cup, then brews far too long
        engine.sample(ts, watts)
        tick(engine, ts)
        named = named or engine.current_profile == "Cup"
    assert named  # it was guessed as a cup on the way
    feed(engine, curve((35, IDLE), start=t + 109))
    assert engine.last_wave.profile is None
    assert engine.current_profile == "Power up"  # back to what it showed before


def test_matching_runs_in_the_executor(engine):
    t = _with_cup(engine)
    engine.hass.async_add_executor_job.jobs.clear()
    t = feed(engine, curve((300, IDLE), start=t))
    for ts, watts in curve(*CUP, start=t):
        engine.sample(ts, watts)
        tick(engine, ts)
    feed(engine, curve((35, IDLE), start=t + 49))
    jobs = engine.hass.async_add_executor_job.jobs
    assert "early_verdict" in jobs  # the checks while the wave runs
    assert jobs[-1] == "classify"  # the match at the end
    assert engine.counts_total == {"Cup": 2}


def test_an_early_check_still_running_is_not_started_twice(engine):
    t = _with_cup(engine)
    feed(engine, curve((300, IDLE), (5, 1300), start=t))
    assert engine.detector.active
    engine.hass.async_add_executor_job.jobs.clear()
    engine._early_busy = True
    engine._recognise_early()
    assert engine.hass.async_add_executor_job.jobs == []


async def test_a_late_early_check_for_an_old_wave_is_dropped(engine):
    _with_cup(engine)
    engine.current_profile = "Power up"
    engine._apply_early = MagicMock()
    stale = engine._wave_number
    engine._wave_number += 1  # a new wave started while the check ran
    await engine._async_recognise_early(stale, [[0.0, 1300.0], [1.0, 1300.0]], {}, 10.0)
    engine._apply_early.assert_not_called()
    assert engine._early_busy is False


def _counted_wave(engine, name, brewing, counters=None, start=1e6):
    engine.record_profile(name, brewing=brewing, counters=counters)
    t = feed(engine, curve((6, IDLE), start=start))
    t = feed(engine, curve(*CUP, start=t))
    return feed(engine, curve((35, IDLE), start=t))


def test_a_profile_adds_to_all_its_counters_and_counts_drinks_once(engine):
    from custom_components.coffee_brew_detector.detector import Profile

    engine.profiles["Cup"] = Profile("Cup", True)  # makes Cup a drink counter
    _counted_wave(engine, "Power up + cup", True, {"Power up": 1, "Cup": 1})
    assert engine.counts_total == {"Power up": 1, "Cup": 1}
    assert engine.counter_names() == {"Power up", "Cup"}
    drink = events(engine, DRINK_EVENT)[-1]
    assert drink["added"] == 1  # one drink: Power up is not a drink counter
    assert drink["counters"] == {"Power up": {"added": 1, "count": 1}, "Cup": {"added": 1, "count": 1}}


def test_a_double_counts_two_drinks(engine):
    _counted_wave(engine, "Double espresso", True, {"Espresso": 2})
    drink = events(engine, DRINK_EVENT)[-1]
    assert (drink["counter"], drink["added"], drink["count"]) == ("Espresso", 2, 2)


def test_update_profile(engine):
    added = []
    engine.add_profile_listener(added.append)
    _counted_wave(engine, "Cup", True)
    assert engine.update_profile("Cup", counters={"Cup": 1, "Coffee": 1}) == {
        "profile": "Cup",
        "brewing": True,
        "counters": {"Cup": 1, "Coffee": 1},
    }
    assert "Coffee" in added and engine.counter_names() == {"Cup", "Coffee"}
    assert engine.update_profile("Cup", brewing=False)["brewing"] is False
    assert engine.update_profile("Latte", brewing=True) is None


def test_deleting_a_profile_removes_only_counters_no_one_else_uses(engine):
    removed = []
    engine.add_profile_removed_listener(removed.append)
    _counted_wave(engine, "Cup", True)
    _counted_wave(engine, "Power up + cup", True, {"Power up": 1, "Cup": 1}, start=2e6)
    assert engine.delete_profile("Power up + cup") is True
    assert removed == ["Power up"]
    assert "Cup" in engine.counts_total


async def test_stored_profiles_of_older_versions_load(engine):
    async def load():
        old = {"drink": True, "examples": [], "counter": "Espresso", "count": 2}
        return {"profiles": {"Double espresso": old, "Cup": {"drink": True, "examples": []}}}

    engine._store.async_load = load
    engine.entry.async_on_unload = MagicMock()
    with (
        patch("custom_components.coffee_brew_detector.engine.async_track_time_interval"),
        patch("custom_components.coffee_brew_detector.engine.async_track_state_change_event"),
    ):
        await engine.async_start()
    assert engine.profiles["Double espresso"].amounts == {"Espresso": 2}
    assert engine.profiles["Cup"].brewing is True


def test_the_early_check_runs_at_most_every_two_seconds(engine):
    t = _with_cup(engine)
    engine.hass.async_add_executor_job.jobs.clear()
    t = feed(engine, curve((300, IDLE), start=t))
    for ts, watts in curve((10, 1300), start=t):  # 20 ticks, one every 0.5 s
        engine.sample(ts, watts)
        tick(engine, ts)
    assert engine.hass.async_add_executor_job.jobs.count("early_verdict") == 5


def test_the_phase_model_is_built_in_the_executor_from_the_examples(engine):
    _with_cup(engine)
    engine._schedule_phase_model()
    assert "build_model" in engine.hass.async_add_executor_job.jobs
    assert set(engine.phase_model.times) == {"Cup"}
    assert engine._model_busy is False


def test_current_action_and_brewing_follow_the_times_per_level(engine):
    from custom_components.coffee_brew_detector.detector import Live, Profile
    from custom_components.coffee_brew_detector.sensor import CurrentActionSensor

    engine.profiles = {
        "Cup": Profile("Cup", True),
        "Espresso": Profile("Espresso", True),
        "Power up": Profile("Power up", False),
    }
    sensor = CurrentActionSensor(engine, "current_action")
    assert sensor.native_value == "idle"
    feed(engine, curve((3, 1300)))
    assert engine.detector.active
    assert sensor.native_value == "starting"
    engine._apply_early(None, None, Live(["Cup", "Espresso", "Power up"], [0, 1, 0, 2, 0], 3))
    assert sensor.native_value == "starting" and not engine.brewing
    engine._apply_early(None, True, Live(["Cup", "Espresso"], [0, 1, 0, 6, 0], 3))
    assert sensor.native_value == "brewing"
    assert engine.brewing  # one check is enough: times per level only ever rule profiles out
    assert sensor.extra_state_attributes == {
        "candidates": ["Cup", "Espresso"],
        "level": 3,
        "level_seconds": {"L1": 1, "L3": 6},
    }
    engine._apply_early(None, True, Live(["Cup"], [0, 1, 0, 25, 0], 3))
    assert sensor.native_value == "Cup"
    engine._apply_early(None, None, Live([], [0, 1, 0, 60, 0], 3))
    assert sensor.native_value == "unknown"


# ---- import from data, file and history ----------------------------------------------------------

BARE_CUP = {"curve": [[0, 600], [5, 1300], [25, 1250], [26, 2], [90, 2]]}


def test_a_bare_wave_makes_a_new_profile_when_brewing_is_said(engine):
    added = []
    engine.add_profile_listener(added.append)
    result = engine.import_profile(BARE_CUP, "Lungo", brewing=True, counters={"Lungo": 2})
    assert result == {"profile": "Lungo", "created": True, "examples": 1}
    p = engine.profiles["Lungo"]
    assert p.brewing and p.counters == {"Lungo": 2} and p.examples[0]["curve"][0] == [0.0, 600.0]
    assert added == ["Lungo"]


@pytest.mark.parametrize(
    ("data", "name", "error"),
    [
        (BARE_CUP, None, "profile name"),
        (BARE_CUP, "Lungo", "needs brewing"),
        ({"curves": [[[0, 600], [1, 650]], [[0, 5], [1, 6]]]}, "Lungo", "0 waves"),
    ],
)
def test_a_bare_wave_needs_a_name_and_for_a_new_profile_brewing(engine, data, name, error):
    with pytest.raises(ValueError, match=error):
        engine.import_profile(data, name, brewing=True if error == "0 waves" else None)
    assert engine.profiles == {}


def test_a_bare_wave_added_to_a_profile_keeps_its_settings(engine):
    learn_cup(engine, min_power_w=50, settle_s=40, counters={"Cup": 1, "Coffee": 1})
    result = engine.import_profile(BARE_CUP, "Cup")
    assert result == {"profile": "Cup", "created": False, "examples": 2}
    p = engine.profiles["Cup"]
    assert (p.brewing, p.min_power_w, p.settle_s, p.counters) == (True, 50, 40, {"Cup": 1, "Coffee": 1})
    engine.import_profile(BARE_CUP, "Cup", brewing=False, counters={"Cup": 2}, min_power_w=80, settle_s=35)
    assert (p.brewing, p.min_power_w, p.settle_s, p.counters) == (False, 80, 35, {"Cup": 2})


def test_a_bare_wave_below_the_minimum_power_is_refused(engine):
    learn_cup(engine)
    with pytest.raises(ValueError, match="below the minimum"):
        engine.import_profile({"watts": [20, 20, 20]}, "Cup", min_power_w=500)
    assert len(engine.profiles["Cup"].examples) == 1


def test_fields_given_win_over_an_exported_profile(engine):
    learn_cup(engine)
    data = engine.export_profile("Cup")
    engine.import_profile(data, "Cup kitchen", brewing=False, counters={"Cup": 3}, min_power_w=70, settle_s=45)
    p = engine.profiles["Cup kitchen"]
    assert (p.brewing, p.counters, p.min_power_w, p.settle_s) == (False, {"Cup": 3}, 70, 45)


def test_something_that_is_neither_an_export_nor_a_wave_is_refused(engine):
    with pytest.raises(ValueError, match="curve, curves or watts"):
        engine.import_profile({"name": "x"})


# a 20 s brew at 10:00 and another at 10:05, as the recorder stores them: changes only
HISTORY = [
    (0.0, 2.0), (5.0, 600.0), (10.0, 1300.0), (25.0, 2.0),
    (300.0, 600.0), (305.0, 1300.0), (320.0, 2.0), (400.0, 2.0),
]  # fmt: skip
START = datetime(2026, 12, 8, 8, 0, tzinfo=UTC)


def history_engine(engine, readings=HISTORY):
    engine._async_readings = AsyncMock(return_value=readings)
    return engine


async def test_history_preview_describes_the_waves_and_changes_nothing(engine):
    history_engine(engine)
    result = await engine.async_import_from_history("Cup", START, START + timedelta(minutes=10))
    assert result["added"] is False and result["found_waves"] == 2
    assert [w["wave_number"] for w in result["waves"]] == [1, 2]
    assert result["waves"][0]["peak_w"] == 1300.0
    assert engine.profiles == {}


async def test_history_adds_the_only_wave_as_an_example(engine):
    history_engine(engine, [*HISTORY[:4], (100.0, 2.0)])
    result = await engine.async_import_from_history(
        "Cup", START, START + timedelta(minutes=2), brewing=True, preview=False
    )
    assert result["added"] and result["created"] and result["examples"] == 1 and result["counted"] == {}
    assert engine.profiles["Cup"].examples[0]["peak_w"] == 1300.0
    assert engine.counts_total == {}


async def test_history_with_two_waves_needs_a_wave_number(engine):
    history_engine(engine)
    end = START + timedelta(minutes=10)
    with pytest.raises(ValueError, match="2 waves"):
        await engine.async_import_from_history("Cup", START, end, brewing=True, preview=False)
    result = await engine.async_import_from_history("Cup", START, end, brewing=True, wave_number=2, preview=False)
    assert result["examples"] == 1
    with pytest.raises(ValueError, match="wave_number 3"):
        await engine.async_import_from_history("Cup", START, end, wave_number=3)


async def test_history_can_also_count_the_missed_drink(engine):
    learn_cup(engine, counters={"Cup": 1, "Coffee": 1})
    before = dict(engine.counts_total)
    history_engine(engine, [*HISTORY[:4], (100.0, 2.0)])
    result = await engine.async_import_from_history(
        "Cup", START, START + timedelta(minutes=2), add_counts=True, preview=False
    )
    assert result["counted"] == {"Cup": 1, "Coffee": 1} and result["examples"] == 2
    assert engine.counts_total == {k: v + 1 for k, v in before.items()}
    assert not events(engine, DRINK_EVENT)[1:]  # an old drink fires no drink event


async def test_history_warns_when_the_wave_looks_like_another_profile(engine):
    engine.import_profile({"watts": [900] * 20}, "Rinsing off", brewing=False)
    history_engine(engine, [*HISTORY[:4], (100.0, 2.0)])
    result = await engine.async_import_from_history("Cup", START, START + timedelta(minutes=2), brewing=True)
    assert any("Cup" in w for w in result["warnings"])


@pytest.mark.parametrize(
    ("start", "end", "readings", "error"),
    [
        (START, START, HISTORY, "after the start"),
        (START, START + timedelta(hours=3), HISTORY, "longer than"),
        (START, START + timedelta(minutes=5), [(0.0, 2.0)], "No readings"),
        (START, START + timedelta(minutes=5), [(0.0, 2.0), (60.0, 3.0)], "No wave"),
    ],
)
async def test_history_says_what_is_wrong_with_the_range(engine, start, end, readings, error):
    history_engine(engine, readings)
    with pytest.raises(ValueError, match=error):
        await engine.async_import_from_history("Cup", start, end, brewing=True, preview=False)


async def test_readings_are_read_from_the_recorder_and_unusable_states_skipped():
    from types import SimpleNamespace as State

    entry = MagicMock()
    entry.data, entry.options = {"power_entity": "sensor.p"}, {}
    e = CoffeeEngine(MagicMock(), entry)
    states = {
        "sensor.p": [
            State(last_updated_timestamp=1.0, state="5.5"),
            State(last_updated_timestamp=2.0, state="unavailable"),
        ]
    }
    with patch(f"{CoffeeEngine.__module__}.get_instance") as get_instance:
        get_instance.return_value.async_add_executor_job = AsyncMock(return_value=states)
        assert await e._async_readings("sensor.p", START, START + timedelta(minutes=1)) == [(1.0, 5.5)]


async def test_history_takes_the_start_level_from_the_noise_around_the_wave(engine):
    noisy = [
        (0.0, 12.0),
        (4.0, 9.0),
        (8.0, 12.0),
        (10.0, 900.0),
        (30.0, 12.0),
        (34.0, 9.0),
        (40.0, 11.0),
        (100.0, 11.0),
    ]
    history_engine(engine, noisy)
    assert engine.detector.start_w == 10.0
    result = await engine.async_import_from_history("Cup", START, START + timedelta(minutes=2), brewing=True)
    assert result["idle_level_w"] == 12.0 and result["start_level_w"] == 15.0
    assert result["waves"][0]["duration_s"] == 19.5


async def test_history_keeps_the_usual_start_level_without_quiet_edges(engine):
    history_engine(engine, [(0.0, 900.0), (20.0, 900.0), (21.0, 2.0)])
    result = await engine.async_import_from_history("Cup", START, START + timedelta(minutes=2), brewing=True)
    assert result["idle_level_w"] is None and result["start_level_w"] == engine.detector.start_w


# ---- a sensor that reports only changes (a generic Zigbee plug) ----------------------------------------


def _at(t):
    return patch("custom_components.coffee_brew_detector.engine.time.time", return_value=t)


def test_learning_confirms_idle_by_the_clock_when_the_sensor_sends_nothing_more(engine):
    engine.record_profile("Cup", brewing=True)
    engine.sample(1_000_000.0, 0.0)  # the one reading; an unchanged value sends no event
    assert engine.learning.phase == PHASE_WAITING_FOR_IDLE
    for second in range(1, 7):
        tick(engine, 1_000_000.0 + second)
    assert engine.learning.phase == PHASE_WAITING_FOR_WAVE


def test_learning_starts_from_the_current_state_of_the_power_entity(engine):
    engine.hass.states.get.return_value = SimpleNamespace(state="0.0")
    engine.record_profile("Cup", brewing=True)
    for second in range(7):
        tick(engine, 1_000_000.0 + second)
    assert engine.learning.phase == PHASE_WAITING_FOR_WAVE


@pytest.mark.parametrize("state", [None, SimpleNamespace(state="unavailable"), SimpleNamespace(state="nan")])
def test_learning_ignores_a_power_state_that_is_not_a_number(engine, state):
    engine.hass.states.get.return_value = state
    engine.record_profile("Cup", brewing=True)
    for second in range(7):
        tick(engine, 1_000_000.0 + second)
    assert engine.learning.phase == PHASE_WAITING_FOR_IDLE


def test_learning_gives_up_when_the_machine_never_gets_idle(engine):
    with _at(1_000_000.0):
        engine.record_profile("Cup", brewing=True, timeout_s=30)
    engine.sample(1_000_000.0, 900.0)  # still heating
    tick(engine, 1_000_029.0)
    assert engine.learning is not None
    tick(engine, 1_000_030.0)
    assert engine.learning is None
    assert events(engine, RECORD_PROFILE_EVENT)[0]["result"] == "timeout"


def _plateau(engine):
    """A wave at 1800 W that started at 1_000_000 s; the sensor then reports nothing more."""
    engine._wave_done = MagicMock()
    feed(engine, curve((6, IDLE), (4, 1800)))
    assert engine.detector.active


def test_a_flat_plateau_does_not_end_the_wave(engine):
    _plateau(engine)
    for second in range(1, 101):  # far longer than the quiet time, with no new reading
        tick(engine, 1_000_010.0 + second)
    assert engine.detector.active
    engine._wave_done.assert_not_called()


def test_the_wave_ends_when_the_power_really_drops(engine):
    _plateau(engine)
    for second in range(1, 41):
        tick(engine, 1_000_010.0 + second)
    engine.sample(1_000_050.0, IDLE)  # the sensor reports the drop
    for second in range(51, 121):
        tick(engine, 1_000_000.0 + second)
    engine._wave_done.assert_called_once()


@pytest.mark.parametrize("state", ["unavailable", "unknown"])
def test_an_unavailable_sensor_stops_the_holding(engine, state):
    _plateau(engine)
    engine._async_entity_changed(MagicMock(data={"new_state": MagicMock(state=state)}))
    for second in range(1, 121):
        tick(engine, 1_000_010.0 + second)
    engine._wave_done.assert_called_once()


def test_a_sensor_silent_for_ten_minutes_is_not_held_forever(engine):
    _plateau(engine)
    for second in range(1, 700):
        tick(engine, 1_000_010.0 + second)
    engine._wave_done.assert_called_once()


def test_a_plug_that_stops_answering_is_not_held(engine):
    _plateau(engine)
    engine.source = "plug"
    for second in range(1, 101):
        tick(engine, 1_000_010.0 + second)
    engine._wave_done.assert_called_once()


async def test_a_pause_lasts_through_a_restart(engine):
    engine.set_detecting(False)
    saved = engine._data()
    assert saved["detecting"] is False
    engine._store.async_load = AsyncMock(return_value=saved)
    with (
        patch("custom_components.coffee_brew_detector.engine.async_track_time_interval"),
        patch("custom_components.coffee_brew_detector.engine.async_track_state_change_event"),
    ):
        await engine.async_start()
    assert engine.detecting is False
    engine.set_detecting(True)
    assert engine._data()["detecting"] is True


async def test_data_saved_before_the_pause_was_kept_means_detecting(engine):
    engine._store.async_load = AsyncMock(return_value={"profiles": {}})
    with (
        patch("custom_components.coffee_brew_detector.engine.async_track_time_interval"),
        patch("custom_components.coffee_brew_detector.engine.async_track_state_change_event"),
    ):
        await engine.async_start()
    assert engine.detecting is True

"""Engine behaviour: detect_profile, counting and profile management."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from conftest import curve

pytest.importorskip("homeassistant")

from custom_components.coffee_brew_detector.engine import (
    DEFAULT_TIMEOUT_S,
    DETECT_PROFILE_EVENT,
    DRINK_EVENT,
    PHASE_RECORDING,
    PHASE_WAITING_FOR_IDLE,
    PHASE_WAITING_FOR_WAVE,
    CoffeeEngine,
)

IDLE = 2.0
CUP = ((20, 1300), (4, 2), (25, 1250))


@pytest.fixture
def engine() -> CoffeeEngine:
    entry = MagicMock()
    entry.data = {"power_entity": "sensor.coffee_power"}
    entry.options = {}
    entry.entry_id = "entry1"
    e = CoffeeEngine(MagicMock(), entry)
    e._save = lambda: None
    return e


def feed(engine: CoffeeEngine, samples) -> float:
    for ts, watts in samples:
        engine.sample(ts, watts)
    return samples[-1][0] + 0.5


def events(engine: CoffeeEngine, event_type: str) -> list[dict]:
    return [c.args[1] for c in engine.hass.bus.async_fire.call_args_list if c.args[0] == event_type]


def test_detect_profile_learns_the_next_wave_and_stops(engine):
    engine.detect_profile("Cup", drink=True)
    assert engine.learning.phase == PHASE_WAITING_FOR_IDLE

    t = feed(engine, curve((6, IDLE)))
    assert engine.learning.phase == PHASE_WAITING_FOR_WAVE
    assert engine.idle_max_w == IDLE

    t = feed(engine, curve(*CUP, start=t))
    assert engine.learning.phase == PHASE_RECORDING

    feed(engine, curve((35, IDLE), start=t))
    assert engine.learning is None
    assert engine.profiles["Cup"].drink is True
    assert len(engine.profiles["Cup"].examples) == 1
    assert engine.counts_total == {"Cup": 1}
    (saved,) = events(engine, DETECT_PROFILE_EVENT)
    assert saved["result"] == "saved"
    assert saved["features"]["peaks"] == 2
    assert engine.profiles["Cup"].examples[0]["curve"][0] == [0.0, 1300.0]
    assert len(events(engine, DRINK_EVENT)) == 1


def test_detect_profile_waits_for_a_running_wave_to_end(engine):
    t = feed(engine, curve((10, 1300)))
    engine.detect_profile("Cup", drink=True)
    t = feed(engine, curve((10, IDLE), start=t))
    assert engine.learning.phase == PHASE_WAITING_FOR_IDLE
    feed(engine, curve((30, IDLE), start=t))
    assert engine.learning.phase == PHASE_WAITING_FOR_WAVE
    assert "Cup" not in engine.profiles


def test_detect_profile_times_out_without_a_wave(engine):
    engine.detect_profile("Espresso", drink=True)
    t = feed(engine, curve((6, IDLE)))
    engine._check_timeout(t + DEFAULT_TIMEOUT_S - 5)
    assert engine.learning is not None
    engine._check_timeout(t + DEFAULT_TIMEOUT_S)
    assert engine.learning is None
    (ev,) = events(engine, DETECT_PROFILE_EVENT)
    assert ev["result"] == "timeout"
    assert "Espresso" not in engine.profiles


def test_existing_profile_gets_another_example(engine):
    for _ in range(2):
        engine.detect_profile("Cup", drink=True)
        t = feed(engine, curve((6, IDLE), start=engine.waves[-1]["ended"] + 60 if engine.waves else 1e6))
        t = feed(engine, curve(*CUP, start=t))
        feed(engine, curve((35, IDLE), start=t))
    assert len(engine.profiles["Cup"].examples) == 2
    assert engine.counts_total["Cup"] == 2


def test_cancel_detect_profile(engine):
    assert engine.cancel_detect_profile() is False
    engine.detect_profile("Cup", drink=True)
    assert engine.cancel_detect_profile() is True
    assert engine.learning is None
    assert events(engine, DETECT_PROFILE_EVENT)[0]["result"] == "cancelled"


def test_learned_profile_is_counted_later(engine):
    engine.detect_profile("Cup", drink=True)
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
    engine.detect_profile("Cup", drink=True)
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


def test_pausing_detection_cancels_detect_profile(engine):
    engine.detect_profile("Cup", drink=True)
    engine.set_detecting(False)
    assert engine.learning is None
    assert events(engine, DETECT_PROFILE_EVENT)[0]["result"] == "cancelled"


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
    engine.detect_profile("Cup", drink=True, **options)
    t = feed(engine, curve((6, IDLE), start=start))
    t = feed(engine, curve(*CUP, start=t))
    return feed(engine, curve((70, IDLE), start=t))


def test_custom_timeout(engine):
    engine.detect_profile("Cup", drink=True, timeout_s=10)
    t = feed(engine, curve((6, IDLE)))
    engine._check_timeout(t + 10)
    assert events(engine, DETECT_PROFILE_EVENT)[0]["result"] == "timeout"


def test_settle_time_keeps_a_long_pause_in_one_wave(engine):
    engine.detect_profile("Long", drink=False, settle_s=60)
    t = feed(engine, curve((6, IDLE)))
    t = feed(engine, curve((10, 1200), (45, IDLE), (10, 1200), start=t))
    assert engine.learning.phase == PHASE_RECORDING  # 45 s pause did not end the wave
    feed(engine, curve((65, IDLE), start=t))
    assert engine.learning is None
    assert engine.profiles["Long"].settle_s == 60
    assert engine.profiles["Long"].examples[0]["peaks"] == 2
    assert engine.detector.quiet_s == 60  # kept for normal detection


def test_min_power_skips_small_waves_while_learning(engine):
    engine.detect_profile("Cup", drink=True, min_power_w=100)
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


def test_profile_sensor_says_idle_between_waves(engine):
    from custom_components.coffee_brew_detector.sensor import ProfileSensor

    sensor = ProfileSensor(engine, "profile")
    assert sensor.native_value == "idle"
    t = feed(engine, curve(*CUP))
    assert sensor.native_value == "detecting"
    feed(engine, curve((35, IDLE), start=t))
    assert sensor.native_value == "idle"
    assert sensor.extra_state_attributes["last_profile"] is None  # nothing learned yet: unknown
    engine.detect_profile("Cup", drink=True)
    assert sensor.native_value == "waiting_for_idle"


def test_recent_profiles_newest_first(engine):
    names = ["Power up", "Cup", "Power up", None, "Cup", "Cup", "Rinsing off"]
    for i, name in enumerate(names):
        engine.waves.append({"id": str(i), "counted": name})
    assert engine.recent_profiles() == ["Rinsing off", "Cup", "Cup", "Power up", "Cup"]
    assert engine.recent_profiles(2) == ["Rinsing off", "Cup"]

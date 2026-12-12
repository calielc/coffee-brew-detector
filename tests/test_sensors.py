"""The sensors, binary sensor, number and switch read the engine and nothing else."""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("homeassistant")

from custom_components.coffee_brew_detector import binary_sensor, button, number, sensor, switch
from custom_components.coffee_brew_detector.detector import Profile
from custom_components.coffee_brew_detector.engine import CoffeeEngine
from custom_components.coffee_brew_detector.maintenance import TASKS
from custom_components.coffee_brew_detector.sensor import (
    CurrentActionSensor,
    ProfileCounter,
    ProfileSensor,
    StatusSensor,
    TaskDateSensor,
)


@pytest.fixture
def engine() -> CoffeeEngine:
    entry = MagicMock()
    entry.data = {"power_entity": "sensor.coffee_power"}
    entry.options = {}
    entry.entry_id = "entry1"
    e = CoffeeEngine(MagicMock(), entry)
    e._save = lambda: None
    return e


def test_the_status_follows_the_engine(engine):
    status = StatusSensor(engine, "status")
    assert status.native_value == "idle"
    engine.detector.feed(1_000_000.0, 500.0)  # a wave is running
    assert status.native_value == "detecting"
    engine.record_profile("Cup", brewing=True)
    assert status.native_value == "waiting_for_idle"
    assert status.extra_state_attributes["recording_profile"] == "Cup"
    engine.learning.phase = "waiting_for_wave"
    assert status.native_value == "waiting_for_wave"
    engine.learning.phase = "recording"
    assert status.native_value == "recording"
    engine.cancel_record_profile()
    engine.set_detecting(False)
    assert status.native_value == "paused"
    assert status.extra_state_attributes["recording_profile"] is None


def test_the_current_action_names_what_the_wave_can_still_be(engine):
    action = CurrentActionSensor(engine, "current_action")
    assert action.native_value == "idle"
    assert action.extra_state_attributes == {"candidates": [], "level": 0, "level_seconds": {}}
    engine.detector.feed(1_000_000.0, 500.0)  # a wave is running
    assert action.native_value == "starting"
    live = MagicMock(candidates=[], level=2, levels=[0, 1.5, 0, 4.0])
    engine.live = live
    assert action.native_value == "unknown"
    live.candidates = ["Espresso"]
    assert action.native_value == "Espresso"
    live.candidates = ["Espresso", "Cup"]
    live.drink.return_value = True
    assert action.native_value == "brewing"
    live.drink.return_value = None
    assert action.native_value == "starting"
    assert action.extra_state_attributes == {
        "candidates": ["Espresso", "Cup"],
        "level": 2,
        "level_seconds": {"L1": 1.5, "L3": 4.0},
    }


def test_the_profile_sensor_lists_every_profile_and_the_last_wave(engine):
    profile = ProfileSensor(engine, "profile")
    assert profile.native_value is None
    assert profile.extra_state_attributes == {"level_bounds_w": [], "profiles": {}}
    engine.profiles["Cup"] = Profile(name="Cup", brewing=True)
    engine.profiles["Cup"].examples.append({"peak_w": 900.0, "curve": [[0, 900]]})
    engine.profiles["Cup"].examples.append({"peak_w": 800.0})
    engine.current_profile = "Cup"
    assert profile.native_value == "Cup"
    attrs = profile.extra_state_attributes["profiles"]["Cup"]
    assert attrs["brewing"] is True and attrs["examples"] == 2 and attrs["examples_with_curve"] == 1
    assert attrs["level_seconds"] == {}
    engine.phase_model = MagicMock(bounds=[10, 100], times={"Cup": MagicMock(low=[0, 1.04, 0], high=[0, 2.06, 0])})
    attrs = profile.extra_state_attributes
    assert attrs["level_bounds_w"] == [10, 100]
    assert attrs["profiles"]["Cup"]["level_seconds"] == {"L1": [1.0, 2.1]}
    engine.last_wave = MagicMock(
        profile="Cup", distance=0.3, levels=[0, 2.0], phase_fits=None, started=5.0, features={"peak_w": 900.0}, curve=[]
    )
    attrs = profile.extra_state_attributes
    assert attrs["last_wave_profile"] == "Cup" and attrs["peak_w"] == 900.0
    assert attrs["last_wave_level_seconds"] == {"L1": 2.0}


def test_a_counter_sensor_counts_and_says_if_it_is_a_drink(engine):
    engine.profiles["Cup"] = Profile(name="Cup", brewing=True)
    engine.profiles["Rinse"] = Profile(name="Rinse", brewing=False)
    cup, rinse, gone = (ProfileCounter(engine, name) for name in ("Cup", "Rinse", "Gone"))
    assert not gone.available
    engine.counts_total = {"Cup": 4, "Gone": 2}
    assert cup.available and gone.available and cup.native_value == 4 and rinse.native_value == 0
    assert (cup.icon, rinse.icon) == ("mdi:coffee", "mdi:counter")
    assert cup.extra_state_attributes == {"drinkable": True, "profiles": {"Cup": 1}}
    assert rinse.extra_state_attributes == {"drinkable": False, "profiles": {"Rinse": 1}}
    assert cup.unique_id == "entry1_count_cup"


def test_a_task_sensor_shows_the_last_done_or_the_due_date(engine):
    task = next(iter(TASKS))
    engine.tasks[task].last_done = date(2026, 12, 1)
    assert TaskDateSensor(engine, task, "last_done").native_value == date(2026, 12, 1)
    assert TaskDateSensor(engine, task, "due").native_value == engine.tasks[task].due


async def test_setup_adds_the_sensors_then_a_counter_for_each_new_profile(engine):
    entry = MagicMock(runtime_data=engine)
    engine.counts_total = {"Cup": 1}
    added = []
    await sensor.async_setup_entry(MagicMock(), entry, lambda entities: added.extend(entities))
    fixed = 3 + 2 * len(TASKS)
    assert len(added) == fixed + 1 and added[-1].counter == "Cup"
    listener = engine._profile_listeners[0]
    listener("Espresso")
    listener("Espresso")  # known already: not added twice
    assert [e.counter for e in added[fixed:]] == ["Cup", "Espresso"]
    assert entry.async_on_unload.call_count == 2


async def test_a_removed_counter_leaves_the_entity_registry(engine):
    entry = MagicMock(runtime_data=engine)
    engine.counts_total = {"Cup": 1}
    added = []
    await sensor.async_setup_entry(MagicMock(), entry, lambda entities: added.extend(entities))
    counter = added[-1]
    counter.entity_id = "sensor.coffee_cup"
    registry = MagicMock()
    removed = engine._profile_removed_listeners[0]
    with patch("custom_components.coffee_brew_detector.sensor.er.async_get", return_value=registry):
        removed("Cup")
        removed("Cup")  # already gone
        removed("Never added")
    registry.async_remove.assert_called_once_with("sensor.coffee_cup")


async def test_setup_adds_the_other_platforms(engine):
    entry = MagicMock(runtime_data=engine)
    for module in (binary_sensor, button, number, switch):
        added = []
        await module.async_setup_entry(MagicMock(), entry, lambda entities, added=added: added.extend(entities))
        assert added, module.__name__


def test_the_brewing_sensor_follows_the_engine(engine):
    sensor_ = binary_sensor.BrewingSensor(engine, "brewing")
    assert not sensor_.is_on
    engine.brewing = True
    assert sensor_.is_on


def test_an_overdue_sensor_is_on_when_the_task_is_due(engine):
    task = next(iter(TASKS))
    overdue = binary_sensor.OverdueSensor(engine, task)
    engine.tasks[task].last_done = date(2000, 1, 1)
    assert overdue.is_on
    engine.mark_done(task)
    assert not overdue.is_on


async def test_the_interval_number_reads_and_sets_the_days(engine):
    task = next(iter(TASKS))
    interval = number.IntervalNumber(engine, task)
    await interval.async_set_native_value(45.0)
    assert interval.native_value == 45 and engine.tasks[task].interval_days == 45

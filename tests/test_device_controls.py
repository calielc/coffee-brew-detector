"""Device controls: the Detection switch, the Cancel recording button and the Record a profile dialog."""

from __future__ import annotations

from unittest.mock import MagicMock, PropertyMock, patch

import pytest

pytest.importorskip("homeassistant")

from homeassistant.data_entry_flow import FlowResultType

from custom_components.coffee_brew_detector.button import CancelRecordingButton
from custom_components.coffee_brew_detector.config_flow import CoffeeBrewDetectorOptionsFlow, counters_from_rows
from custom_components.coffee_brew_detector.engine import CoffeeEngine
from custom_components.coffee_brew_detector.switch import DetectionSwitch


@pytest.fixture
def engine() -> CoffeeEngine:
    entry = MagicMock()
    entry.data = {"power_entity": "sensor.coffee_power"}
    entry.options = {}
    entry.entry_id = "entry1"
    e = CoffeeEngine(MagicMock(), entry)
    e._save = lambda: None
    return e


@pytest.fixture
def flow(engine):
    flow = CoffeeBrewDetectorOptionsFlow()
    flow.hass = MagicMock()
    flow.handler = "entry1"
    flow.flow_id = "flow1"
    entry = MagicMock(runtime_data=engine, data={"power_entity": "sensor.coffee_power"}, options={})
    with patch.object(CoffeeBrewDetectorOptionsFlow, "config_entry", new_callable=PropertyMock, return_value=entry):
        yield flow


async def test_detection_switch_pauses_and_resumes(engine):
    switch = DetectionSwitch(engine, "detection")
    assert switch.is_on
    await switch.async_turn_off()
    assert not engine.detecting and not switch.is_on
    await switch.async_turn_on()
    assert engine.detecting


async def test_cancel_recording_button_is_available_only_while_recording(engine):
    button = CancelRecordingButton(engine, "cancel_recording")
    assert not button.available
    engine.record_profile("Cup", brewing=True)
    assert button.available
    await button.async_press()
    assert engine.learning is None and not button.available


async def test_options_open_on_a_menu(flow):
    result = await flow.async_step_init()
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["record_profile", "readings"]


async def test_record_dialog_starts_a_recording(flow, engine):
    form = await flow.async_step_record_profile()
    assert form["type"] is FlowResultType.FORM
    result = await flow.async_step_record_profile(
        {
            "profile": " Power up + cup ",
            "brewing": True,
            "counters": [{"counter": "Power up", "amount": 1}, {"counter": " Cup ", "amount": 1.0}],
            "timeout": 90,
        }
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "recording"
    learn = engine.learning
    assert (learn.profile, learn.brewing, learn.counters, learn.timeout_s) == (
        "Power up + cup",
        True,
        {"Power up": 1, "Cup": 1},
        90.0,
    )
    assert learn.settle_s is None and learn.min_power_w is None


async def test_record_dialog_rejects_bad_counters_and_paused_detection(flow, engine):
    engine.set_detecting(False)
    result = await flow.async_step_record_profile(
        {"profile": "Cup", "brewing": True, "counters": [{"counter": "Cup", "amount": 0}], "timeout": 60}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"counters": "invalid_counters", "base": "paused"}
    assert engine.learning is None


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        (None, None),
        ([], None),
        ([{"counter": "Espresso", "amount": 2}], {"Espresso": 2}),
        ([{"counter": "Cup"}], {"Cup": 1}),
    ],
)
def test_counter_rows_become_a_map(rows, expected):
    assert counters_from_rows(rows) == expected


@pytest.mark.parametrize(
    "rows",
    [
        [{"counter": "Cup", "amount": 1}, {"counter": "Cup", "amount": 2}],
        [{"counter": " ", "amount": 1}],
        [{"counter": "Cup", "amount": 1.5}],
        [{"counter": "Cup", "amount": 11}],
    ],
)
def test_bad_counter_rows_are_refused(rows):
    with pytest.raises(ValueError):
        counters_from_rows(rows)


async def test_the_counter_rows_offer_the_existing_counters(flow, engine):
    engine.counts_total = {"Cup": 4, "Espresso": 3}
    form = await flow.async_step_record_profile()
    field = next(v for k, v in form["data_schema"].schema.items() if k == "counters")
    options = field.config["fields"]["counter"]["selector"].config["options"]
    assert options == ["Cup", "Espresso"]

"""The setup dialog, the plug check and the options that change the readings."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import aiohttp
import pytest

pytest.importorskip("homeassistant")

from homeassistant.data_entry_flow import FlowResultType

from custom_components.coffee_brew_detector import config_flow
from custom_components.coffee_brew_detector.config_flow import (
    CoffeeBrewDetectorConfigFlow,
    CoffeeBrewDetectorOptionsFlow,
    detect_plug_host,
)

MODULE = "custom_components.coffee_brew_detector.config_flow"


@pytest.fixture
def setup_flow():
    flow = CoffeeBrewDetectorConfigFlow()
    flow.hass = MagicMock()
    flow.context = {}
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = MagicMock()
    return flow


def _registries(entity, device):
    entities, devices = MagicMock(), MagicMock()
    entities.async_get.return_value = entity
    devices.async_get.return_value = device
    return patch(f"{MODULE}.er.async_get", return_value=entities), patch(f"{MODULE}.dr.async_get", return_value=devices)


@pytest.mark.parametrize(
    ("entity", "device", "host"),
    [
        (None, None, None),
        (SimpleNamespace(device_id=None), None, None),
        (SimpleNamespace(device_id="d"), None, None),
        (SimpleNamespace(device_id="d"), SimpleNamespace(manufacturer="Zigbee Co", configuration_url=None), None),
        (SimpleNamespace(device_id="d"), SimpleNamespace(manufacturer=None, configuration_url=None), None),
        (SimpleNamespace(device_id="d"), SimpleNamespace(manufacturer="Shelly", configuration_url=None), None),
        (
            SimpleNamespace(device_id="d"),
            SimpleNamespace(manufacturer="Shelly", configuration_url="http://192.168.1.50/"),
            "192.168.1.50",
        ),
    ],
)
def test_only_a_shelly_plug_with_a_web_address_gives_a_host(entity, device, host):
    entities, devices = _registries(entity, device)
    with entities, devices:
        assert detect_plug_host(MagicMock(), "sensor.coffee_power") == host


async def test_the_first_step_asks_for_a_name_and_a_power_sensor(setup_flow):
    form = await setup_flow.async_step_user()
    assert form["type"] is FlowResultType.FORM and form["step_id"] == "user"


async def test_the_first_step_remembers_the_answer_and_moves_on(setup_flow):
    entities, devices = _registries(None, None)
    with entities, devices:
        form = await setup_flow.async_step_user({"name": "Kitchen", "power_entity": "sensor.coffee_power"})
    setup_flow.async_set_unique_id.assert_awaited_once_with("sensor.coffee_power")
    assert form["step_id"] == "poll" and form["description_placeholders"] == {"detected": "none"}


async def test_the_poll_step_creates_the_entry_without_a_plug_address(setup_flow):
    setup_flow._data = {"name": "Kitchen", "power_entity": "sensor.coffee_power"}
    result = await setup_flow.async_step_poll({"plug_host": "  ", "poll_seconds": 2})
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["title"] == "Kitchen"
    assert result["data"] == {
        "name": "Kitchen",
        "power_entity": "sensor.coffee_power",
        "plug_host": "",
        "poll_seconds": 2.0,
    }


async def test_the_poll_step_checks_a_plug_address_before_it_keeps_it(setup_flow):
    setup_flow._data = {"name": "Kitchen", "power_entity": "sensor.coffee_power"}
    entities, devices = _registries(None, None)
    with patch(f"{MODULE}._plug_ok", AsyncMock(return_value=False)), entities, devices:
        form = await setup_flow.async_step_poll({"plug_host": "10.0.0.9", "poll_seconds": 0.5})
    assert form["type"] is FlowResultType.FORM and form["errors"] == {"plug_host": "cannot_connect"}
    with patch(f"{MODULE}._plug_ok", AsyncMock(return_value=True)):
        result = await setup_flow.async_step_poll({"plug_host": "10.0.0.9", "poll_seconds": 0.5})
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["data"]["plug_host"] == "10.0.0.9"


async def test_the_poll_step_suggests_the_detected_plug(setup_flow):
    setup_flow._data = {"name": "Kitchen", "power_entity": "sensor.coffee_power"}
    with patch(f"{MODULE}.detect_plug_host", return_value="192.168.1.50"):
        form = await setup_flow.async_step_poll()
    assert form["description_placeholders"] == {"detected": "192.168.1.50"}


def test_the_options_flow_belongs_to_the_entry():
    assert isinstance(CoffeeBrewDetectorConfigFlow.async_get_options_flow(MagicMock()), CoffeeBrewDetectorOptionsFlow)


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (12.0, True),
        (KeyError("power"), False),
        (TypeError("null"), False),
        (TimeoutError(), False),
        (aiohttp.ClientError(), False),
    ],
)
async def test_a_plug_is_ok_when_it_answers_with_a_power_reading(outcome, expected):
    reader = AsyncMock(side_effect=outcome) if isinstance(outcome, Exception) else AsyncMock(return_value=outcome)
    with patch(f"{MODULE}.read_plug", reader), patch(f"{MODULE}.async_get_clientsession"):
        assert await config_flow._plug_ok(MagicMock(), "10.0.0.9") is expected


# ---- the options -------------------------------------------------------------------------------------


@pytest.fixture
def options_flow():
    flow = CoffeeBrewDetectorOptionsFlow()
    flow.hass = MagicMock()
    flow.handler = "entry1"
    flow.flow_id = "flow1"
    entry = MagicMock(runtime_data=None, data={"power_entity": "sensor.coffee_power"}, options={"poll_seconds": 3})
    with patch.object(CoffeeBrewDetectorOptionsFlow, "config_entry", new_callable=PropertyMock, return_value=entry):
        yield flow


async def test_recording_needs_a_loaded_entry(options_flow):
    result = await options_flow.async_step_record_profile()
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "not_loaded"


async def test_the_record_dialog_asks_for_a_name(options_flow):
    options_flow.config_entry.runtime_data = MagicMock(profiles={}, detecting=True)
    options_flow.config_entry.runtime_data.counter_names.return_value = []
    result = await options_flow.async_step_record_profile({"profile": "  ", "brewing": False, "timeout": 60})
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"profile": "no_name"}


async def test_the_readings_dialog_shows_the_current_values(options_flow):
    form = await options_flow.async_step_readings()
    assert form["type"] is FlowResultType.FORM and form["step_id"] == "readings"


async def test_the_readings_dialog_saves_the_plug_and_the_poll_time(options_flow):
    with patch(f"{MODULE}._plug_ok", AsyncMock(return_value=True)):
        result = await options_flow.async_step_readings({"plug_host": " 10.0.0.9 ", "poll_seconds": 1})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"plug_host": "10.0.0.9", "poll_seconds": 1.0}


async def test_the_readings_dialog_refuses_a_plug_that_does_not_answer(options_flow):
    with patch(f"{MODULE}._plug_ok", AsyncMock(return_value=False)):
        form = await options_flow.async_step_readings({"plug_host": "10.0.0.9", "poll_seconds": 1})
    assert form["type"] is FlowResultType.FORM and form["errors"] == {"plug_host": "cannot_connect"}

"""Coffee Brew Detector: count drinks from a coffee maker's power curve."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import (
    ATTR_CONFIG_ENTRY,
    ATTR_COUNT,
    ATTR_DRINK,
    ATTR_PROFILE,
    DOMAIN,
    SERVICE_DELETE_PROFILE,
    SERVICE_LABEL,
    SERVICE_SET_COUNT,
    SERVICE_START_DETECTION,
    SERVICE_START_RECORDING,
    SERVICE_STOP_DETECTION,
    SERVICE_STOP_RECORDING,
)
from .engine import CoffeeEngine

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]

type CoffeeConfigEntry = ConfigEntry[CoffeeEngine]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

LABEL_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_PROFILE): cv.string,
        vol.Optional(ATTR_DRINK): cv.boolean,
        vol.Optional(ATTR_CONFIG_ENTRY): cv.string,
    }
)
ENTRY_SCHEMA = vol.Schema({vol.Optional(ATTR_CONFIG_ENTRY): cv.string})
STOP_RECORDING_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_PROFILE): cv.string,
        vol.Required(ATTR_DRINK): cv.boolean,
        vol.Optional(ATTR_CONFIG_ENTRY): cv.string,
    }
)
DELETE_SCHEMA = vol.Schema(
    {vol.Required(ATTR_PROFILE): cv.string, vol.Optional(ATTR_CONFIG_ENTRY): cv.string}
)
SET_COUNT_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_PROFILE): cv.string,
        vol.Required(ATTR_COUNT): vol.All(vol.Coerce(int), vol.Range(min=0)),
        vol.Optional(ATTR_CONFIG_ENTRY): cv.string,
    }
)


def _engine(hass: HomeAssistant, call: ServiceCall) -> CoffeeEngine:
    entries = [
        e
        for e in hass.config_entries.async_loaded_entries(DOMAIN)
        if ATTR_CONFIG_ENTRY not in call.data or e.entry_id == call.data[ATTR_CONFIG_ENTRY]
    ]
    if len(entries) != 1:
        raise ServiceValidationError(
            "Give config_entry_id: there is not exactly one matching coffee maker"
        )
    return entries[0].runtime_data


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async def label(call: ServiceCall) -> ServiceResponse:
        engine = _engine(hass, call)
        result = engine.label(call.data[ATTR_PROFILE].strip(), call.data.get(ATTR_DRINK))
        if not result["waves_labelled"]:
            raise ServiceValidationError("No recorded or last wave to label yet")
        return result

    async def delete_profile(call: ServiceCall) -> None:
        if not _engine(hass, call).delete_profile(call.data[ATTR_PROFILE]):
            raise ServiceValidationError(f"No profile named {call.data[ATTR_PROFILE]}")

    hass.services.async_register(
        DOMAIN, SERVICE_LABEL, label, schema=LABEL_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    async def start_recording(call: ServiceCall) -> None:
        _engine(hass, call).start_recording()

    async def stop_recording(call: ServiceCall) -> ServiceResponse:
        engine = _engine(hass, call)
        profile = call.data[ATTR_PROFILE].strip()
        if not profile:
            raise ServiceValidationError("Give a profile name")
        if not engine.recorded and not engine.detector.active:
            engine.stop_recording()
            raise ServiceValidationError("Nothing was recorded, so there is no wave to label")
        return engine.label(profile, call.data[ATTR_DRINK])

    hass.services.async_register(DOMAIN, SERVICE_DELETE_PROFILE, delete_profile, schema=DELETE_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_START_RECORDING, start_recording, schema=ENTRY_SCHEMA)
    hass.services.async_register(
        DOMAIN,
        SERVICE_STOP_RECORDING,
        stop_recording,
        schema=STOP_RECORDING_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def start_detection(call: ServiceCall) -> None:
        _engine(hass, call).set_detecting(True)

    async def stop_detection(call: ServiceCall) -> None:
        _engine(hass, call).set_detecting(False)

    hass.services.async_register(DOMAIN, SERVICE_START_DETECTION, start_detection, schema=ENTRY_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_STOP_DETECTION, stop_detection, schema=ENTRY_SCHEMA)

    async def set_count(call: ServiceCall) -> ServiceResponse:
        profile = call.data[ATTR_PROFILE].strip()
        result = _engine(hass, call).set_count(profile, call.data[ATTR_COUNT])
        if result is None:
            raise ServiceValidationError(f"No profile named {profile}")
        return result

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_COUNT,
        set_count,
        schema=SET_COUNT_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: CoffeeConfigEntry) -> bool:
    engine = CoffeeEngine(hass, entry)
    await engine.async_start()
    entry.runtime_data = engine
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: CoffeeConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: CoffeeConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        await entry.runtime_data.async_stop()
    return ok

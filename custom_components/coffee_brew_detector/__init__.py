"""Coffee Brew Detector: count drinks from a coffee maker's power curve."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.typing import ConfigType
import voluptuous as vol

from .const import (
    ATTR_CONFIG_ENTRY,
    ATTR_COUNT,
    ATTR_DRINK,
    ATTR_KEEP_COUNTER,
    ATTR_PROFILE,
    DOMAIN,
    SERVICE_CANCEL_DETECT_PROFILE,
    SERVICE_DELETE_PROFILE,
    SERVICE_DETECT_PROFILE,
    SERVICE_LABEL,
    SERVICE_SET_COUNT,
    SERVICE_START_DETECTION,
    SERVICE_STOP_DETECTION,
)
from .engine import CoffeeEngine

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]

type CoffeeConfigEntry = ConfigEntry[CoffeeEngine]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PROFILE_NAME = vol.All(cv.string, vol.Strip, vol.Length(min=1))
ENTRY = {vol.Optional(ATTR_CONFIG_ENTRY): cv.string}

ENTRY_SCHEMA = vol.Schema(ENTRY)
DETECT_PROFILE_SCHEMA = vol.Schema(
    {vol.Required(ATTR_PROFILE): PROFILE_NAME, vol.Required(ATTR_DRINK): cv.boolean, **ENTRY}
)
LABEL_SCHEMA = vol.Schema({vol.Required(ATTR_PROFILE): PROFILE_NAME, vol.Optional(ATTR_DRINK): cv.boolean, **ENTRY})
DELETE_SCHEMA = vol.Schema(
    {vol.Required(ATTR_PROFILE): PROFILE_NAME, vol.Optional(ATTR_KEEP_COUNTER, default=False): cv.boolean, **ENTRY}
)
SET_COUNT_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_PROFILE): PROFILE_NAME,
        vol.Required(ATTR_COUNT): vol.All(vol.Coerce(int), vol.Range(min=0)),
        **ENTRY,
    }
)


def _engine(hass: HomeAssistant, call: ServiceCall) -> CoffeeEngine:
    entries = [
        e
        for e in hass.config_entries.async_loaded_entries(DOMAIN)
        if ATTR_CONFIG_ENTRY not in call.data or e.entry_id == call.data[ATTR_CONFIG_ENTRY]
    ]
    if len(entries) != 1:
        raise ServiceValidationError("Give config_entry_id: there is not exactly one matching coffee maker")
    return entries[0].runtime_data


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async def detect_profile(call: ServiceCall) -> None:
        engine = _engine(hass, call)
        if not engine.detecting:
            raise ServiceValidationError("Detection is paused; call start_detection first")
        engine.detect_profile(call.data[ATTR_PROFILE], call.data[ATTR_DRINK])

    async def cancel_detect_profile(call: ServiceCall) -> None:
        if not _engine(hass, call).cancel_detect_profile():
            raise ServiceValidationError("No profile detection is running")

    async def label(call: ServiceCall) -> ServiceResponse:
        result = _engine(hass, call).label(call.data[ATTR_PROFILE], call.data.get(ATTR_DRINK))
        if result is None:
            raise ServiceValidationError("There is no wave to label yet")
        return result

    async def set_count(call: ServiceCall) -> ServiceResponse:
        result = _engine(hass, call).set_count(call.data[ATTR_PROFILE], call.data[ATTR_COUNT])
        if result is None:
            raise ServiceValidationError(f"No profile named {call.data[ATTR_PROFILE]}")
        return result

    async def delete_profile(call: ServiceCall) -> None:
        if not _engine(hass, call).delete_profile(call.data[ATTR_PROFILE], call.data[ATTR_KEEP_COUNTER]):
            raise ServiceValidationError(f"No profile named {call.data[ATTR_PROFILE]}")

    async def start_detection(call: ServiceCall) -> None:
        _engine(hass, call).set_detecting(True)

    async def stop_detection(call: ServiceCall) -> None:
        _engine(hass, call).set_detecting(False)

    register = hass.services.async_register
    register(DOMAIN, SERVICE_DETECT_PROFILE, detect_profile, schema=DETECT_PROFILE_SCHEMA)
    register(DOMAIN, SERVICE_CANCEL_DETECT_PROFILE, cancel_detect_profile, schema=ENTRY_SCHEMA)
    register(DOMAIN, SERVICE_LABEL, label, schema=LABEL_SCHEMA, supports_response=SupportsResponse.OPTIONAL)
    register(DOMAIN, SERVICE_SET_COUNT, set_count, schema=SET_COUNT_SCHEMA, supports_response=SupportsResponse.OPTIONAL)
    register(DOMAIN, SERVICE_DELETE_PROFILE, delete_profile, schema=DELETE_SCHEMA)
    register(DOMAIN, SERVICE_START_DETECTION, start_detection, schema=ENTRY_SCHEMA)
    register(DOMAIN, SERVICE_STOP_DETECTION, stop_detection, schema=ENTRY_SCHEMA)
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

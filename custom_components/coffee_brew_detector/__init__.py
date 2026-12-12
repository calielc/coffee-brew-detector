"""Coffee Brew Detector: count drinks from a coffee maker's power curve."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .const import (
    ATTR_ADD_COUNTS,
    ATTR_BREWING,
    ATTR_CONFIG_ENTRY,
    ATTR_COUNT,
    ATTR_COUNTER,
    ATTR_COUNTERS,
    ATTR_DATE,
    ATTR_DRINK,
    ATTR_END,
    ATTR_ENTITY_ID,
    ATTR_FILE,
    ATTR_KEEP_COUNTER,
    ATTR_MIN_POWER,
    ATTR_PREVIEW,
    ATTR_PROFILE,
    ATTR_PROFILE_DATA,
    ATTR_REPLACE,
    ATTR_SETTLE_TIME,
    ATTR_START,
    ATTR_TASK,
    ATTR_TIMEOUT,
    ATTR_WAVE_NUMBER,
    DOMAIN,
    SERVICE_CANCEL_RECORD_PROFILE,
    SERVICE_DELETE_PROFILE,
    SERVICE_EXPORT_PROFILE,
    SERVICE_EXPORT_TO_FILE,
    SERVICE_IMPORT_FROM_DATA,
    SERVICE_IMPORT_FROM_FILE,
    SERVICE_IMPORT_FROM_HISTORY,
    SERVICE_IMPORT_PROFILE,
    SERVICE_MARK_DONE,
    SERVICE_RECORD_PROFILE,
    SERVICE_SET_COUNT,
    SERVICE_START_DETECTION,
    SERVICE_STOP_DETECTION,
    SERVICE_UPDATE_PROFILE,
)
from .engine import DEFAULT_TIMEOUT_S, CoffeeEngine
from .maintenance import TASKS

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.NUMBER, Platform.SENSOR, Platform.SWITCH]

type CoffeeConfigEntry = ConfigEntry[CoffeeEngine]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PROFILE_NAME = vol.All(cv.string, vol.Strip, vol.Length(min=1))
ENTRY = {vol.Optional(ATTR_CONFIG_ENTRY): cv.string}

ENTRY_SCHEMA = vol.Schema(ENTRY)
SECONDS = vol.All(vol.Coerce(float), vol.Range(min=1, max=3600))
COUNTERS = vol.All(vol.Schema({PROFILE_NAME: vol.All(vol.Coerce(int), vol.Range(min=1, max=10))}), vol.Length(min=1))
MIN_POWER = vol.All(vol.Coerce(float), vol.Range(min=0, max=5000))


def _brewing_and_counters(data: dict) -> dict:
    """Accept the old field names: drink for brewing, counter + count for counters."""
    data = dict(data)
    if ATTR_DRINK in data:
        data.setdefault(ATTR_BREWING, data.pop(ATTR_DRINK))
    counter, count = data.pop(ATTR_COUNTER, None), data.pop(ATTR_COUNT, None)
    if (counter or count) and ATTR_COUNTERS not in data:
        data[ATTR_COUNTERS] = {counter or data[ATTR_PROFILE]: count or 1}
    return data


RECORD_PROFILE_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required(ATTR_PROFILE): PROFILE_NAME,
            vol.Exclusive(ATTR_BREWING, "brewing"): cv.boolean,
            vol.Exclusive(ATTR_DRINK, "brewing"): cv.boolean,  # old name of brewing
            vol.Optional(ATTR_TIMEOUT, default=DEFAULT_TIMEOUT_S): SECONDS,
            vol.Optional(ATTR_SETTLE_TIME): SECONDS,
            vol.Optional(ATTR_MIN_POWER): MIN_POWER,
            vol.Exclusive(ATTR_COUNTERS, "counters"): COUNTERS,
            vol.Exclusive(ATTR_COUNTER, "counters"): PROFILE_NAME,  # old: one counter...
            vol.Optional(ATTR_COUNT): vol.All(vol.Coerce(int), vol.Range(min=1, max=10)),  # ...and its amount
            **ENTRY,
        }
    ),
    _brewing_and_counters,
    vol.Schema({vol.Required(ATTR_BREWING): cv.boolean}, extra=vol.ALLOW_EXTRA),
)
UPDATE_PROFILE_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required(ATTR_PROFILE): PROFILE_NAME,
            vol.Optional(ATTR_BREWING): cv.boolean,
            vol.Optional(ATTR_COUNTERS): COUNTERS,
            vol.Optional(ATTR_SETTLE_TIME): SECONDS,
            vol.Optional(ATTR_MIN_POWER): MIN_POWER,
            **ENTRY,
        }
    ),
    cv.has_at_least_one_key(ATTR_BREWING, ATTR_COUNTERS, ATTR_SETTLE_TIME, ATTR_MIN_POWER),
)
MARK_DONE_SCHEMA = vol.Schema({vol.Required(ATTR_TASK): vol.In(list(TASKS)), vol.Optional(ATTR_DATE): cv.date, **ENTRY})
EXPORT_SCHEMA = vol.Schema({vol.Required(ATTR_PROFILE): PROFILE_NAME, vol.Optional(ATTR_FILE): cv.string, **ENTRY})
PROFILE_SETTINGS = {
    vol.Optional(ATTR_BREWING): cv.boolean,
    vol.Optional(ATTR_COUNTERS): COUNTERS,
    vol.Optional(ATTR_MIN_POWER): MIN_POWER,
    vol.Optional(ATTR_SETTLE_TIME): SECONDS,
}
IMPORT_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_PROFILE_DATA): dict,
        vol.Optional(ATTR_PROFILE): PROFILE_NAME,
        **PROFILE_SETTINGS,
        vol.Optional(ATTR_REPLACE, default=False): cv.boolean,
        **ENTRY,
    }
)
IMPORT_FILE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_FILE): cv.string,
        vol.Optional(ATTR_PROFILE): PROFILE_NAME,
        **PROFILE_SETTINGS,
        vol.Optional(ATTR_REPLACE, default=False): cv.boolean,
        **ENTRY,
    }
)
IMPORT_HISTORY_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_PROFILE): PROFILE_NAME,
        vol.Required(ATTR_START): cv.datetime,
        vol.Required(ATTR_END): cv.datetime,
        vol.Optional(ATTR_ENTITY_ID): cv.entity_id,
        vol.Optional(ATTR_WAVE_NUMBER): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
        **PROFILE_SETTINGS,
        vol.Optional(ATTR_ADD_COUNTS, default=False): cv.boolean,
        vol.Optional(ATTR_REPLACE, default=False): cv.boolean,
        vol.Optional(ATTR_PREVIEW, default=True): cv.boolean,
        **ENTRY,
    }
)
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
    async def record_profile(call: ServiceCall) -> None:
        engine = _engine(hass, call)
        if not engine.detecting:
            raise ServiceValidationError("Detection is paused; call start_detection first")
        engine.record_profile(
            call.data[ATTR_PROFILE],
            call.data[ATTR_BREWING],
            timeout_s=call.data[ATTR_TIMEOUT],
            settle_s=call.data.get(ATTR_SETTLE_TIME),
            min_power_w=call.data.get(ATTR_MIN_POWER),
            counters=call.data.get(ATTR_COUNTERS),
        )

    async def update_profile(call: ServiceCall) -> ServiceResponse:
        result = _engine(hass, call).update_profile(
            call.data[ATTR_PROFILE],
            brewing=call.data.get(ATTR_BREWING),
            counters=call.data.get(ATTR_COUNTERS),
            min_power_w=call.data.get(ATTR_MIN_POWER),
            settle_s=call.data.get(ATTR_SETTLE_TIME),
        )
        if result is None:
            raise ServiceValidationError(f"No profile named {call.data[ATTR_PROFILE]}")
        return result

    async def cancel_record_profile(call: ServiceCall) -> None:
        if not _engine(hass, call).cancel_record_profile():
            raise ServiceValidationError("No profile recording is running")

    async def set_count(call: ServiceCall) -> ServiceResponse:
        result = _engine(hass, call).set_count(call.data[ATTR_PROFILE], call.data[ATTR_COUNT])
        if result is None:
            raise ServiceValidationError(f"No profile named {call.data[ATTR_PROFILE]}")
        return result

    async def delete_profile(call: ServiceCall) -> None:
        if not _engine(hass, call).delete_profile(call.data[ATTR_PROFILE], call.data[ATTR_KEEP_COUNTER]):
            raise ServiceValidationError(f"No profile named {call.data[ATTR_PROFILE]}")

    def _settings(call: ServiceCall) -> dict:
        return {
            "brewing": call.data.get(ATTR_BREWING),
            "counters": call.data.get(ATTR_COUNTERS),
            "min_power_w": call.data.get(ATTR_MIN_POWER),
            "settle_s": call.data.get(ATTR_SETTLE_TIME),
        }

    def _allowed_path(path: str) -> Path:
        full = Path(hass.config.path(path))  # a relative path is inside the config folder
        if not hass.config.is_allowed_path(str(full)):
            raise ServiceValidationError(
                f"{full} is not an allowed path: it must be inside the config folder or in allowlist_external_dirs"
            )
        if full.suffix.lower() != ".json":
            raise ServiceValidationError(f"{full} is not a .json file")
        if full.resolve().is_relative_to(Path(hass.config.path(".storage")).resolve()):
            raise ServiceValidationError(f"{full} is in .storage, where Home Assistant keeps its own data")
        return full

    async def export_to_file(call: ServiceCall) -> ServiceResponse:
        result = _engine(hass, call).export_profile(call.data[ATTR_PROFILE])
        if result is None:
            raise ServiceValidationError(f"No profile named {call.data[ATTR_PROFILE]}")
        if ATTR_FILE in call.data:
            path = _allowed_path(call.data[ATTR_FILE])

            def write() -> None:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

            try:
                await hass.async_add_executor_job(write)
            except OSError as err:
                raise ServiceValidationError(f"Cannot write {path}: {err}") from err
        return result

    async def _import(call: ServiceCall, data: object) -> ServiceResponse:
        try:
            return _engine(hass, call).import_profile(
                data, call.data.get(ATTR_PROFILE), call.data[ATTR_REPLACE], **_settings(call)
            )
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err

    async def import_from_data(call: ServiceCall) -> ServiceResponse:
        return await _import(call, call.data[ATTR_PROFILE_DATA])

    async def import_from_file(call: ServiceCall) -> ServiceResponse:
        path = _allowed_path(call.data[ATTR_FILE])
        try:
            text = await hass.async_add_executor_job(path.read_text, "utf-8")
            data = json.loads(text)
        except (OSError, ValueError) as err:
            raise ServiceValidationError(f"Cannot read {path} as JSON: {err}") from err
        return await _import(call, data)

    async def import_from_history(call: ServiceCall) -> ServiceResponse:
        start, end = dt_util.as_utc(call.data[ATTR_START]), dt_util.as_utc(call.data[ATTR_END])
        try:
            return await _engine(hass, call).async_import_from_history(
                call.data[ATTR_PROFILE],
                start,
                end,
                entity_id=call.data.get(ATTR_ENTITY_ID),
                wave_number=call.data.get(ATTR_WAVE_NUMBER),
                add_counts=call.data[ATTR_ADD_COUNTS],
                replace=call.data[ATTR_REPLACE],
                preview=call.data[ATTR_PREVIEW],
                **_settings(call),
            )
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err

    def deprecated(old: str, new: str, handler):
        async def run(call: ServiceCall) -> ServiceResponse:
            _LOGGER.warning("The action %s.%s is deprecated and will be removed; use %s.%s", DOMAIN, old, DOMAIN, new)
            return await handler(call)

        return run

    async def mark_done(call: ServiceCall) -> ServiceResponse:
        day = call.data.get(ATTR_DATE)
        if day is not None and day > dt_util.now().date():
            raise ServiceValidationError("The date is in the future")
        return _engine(hass, call).mark_done(call.data[ATTR_TASK], day)

    async def start_detection(call: ServiceCall) -> None:
        _engine(hass, call).set_detecting(True)

    async def stop_detection(call: ServiceCall) -> None:
        _engine(hass, call).set_detecting(False)

    register = hass.services.async_register
    register(DOMAIN, SERVICE_RECORD_PROFILE, record_profile, schema=RECORD_PROFILE_SCHEMA)
    register(DOMAIN, SERVICE_CANCEL_RECORD_PROFILE, cancel_record_profile, schema=ENTRY_SCHEMA)
    register(DOMAIN, SERVICE_SET_COUNT, set_count, schema=SET_COUNT_SCHEMA, supports_response=SupportsResponse.OPTIONAL)
    register(DOMAIN, SERVICE_DELETE_PROFILE, delete_profile, schema=DELETE_SCHEMA)
    register(
        DOMAIN,
        SERVICE_UPDATE_PROFILE,
        update_profile,
        schema=UPDATE_PROFILE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    optional = SupportsResponse.OPTIONAL
    register(DOMAIN, SERVICE_EXPORT_TO_FILE, export_to_file, schema=EXPORT_SCHEMA, supports_response=optional)
    register(DOMAIN, SERVICE_IMPORT_FROM_DATA, import_from_data, schema=IMPORT_DATA_SCHEMA, supports_response=optional)
    register(DOMAIN, SERVICE_IMPORT_FROM_FILE, import_from_file, schema=IMPORT_FILE_SCHEMA, supports_response=optional)
    register(
        DOMAIN,
        SERVICE_IMPORT_FROM_HISTORY,
        import_from_history,
        schema=IMPORT_HISTORY_SCHEMA,
        supports_response=optional,
    )
    register(  # old names, kept for one release
        DOMAIN,
        SERVICE_EXPORT_PROFILE,
        deprecated(SERVICE_EXPORT_PROFILE, SERVICE_EXPORT_TO_FILE, export_to_file),
        schema=EXPORT_SCHEMA,
        supports_response=optional,
    )
    register(
        DOMAIN,
        SERVICE_IMPORT_PROFILE,
        deprecated(SERVICE_IMPORT_PROFILE, SERVICE_IMPORT_FROM_DATA, import_from_data),
        schema=IMPORT_DATA_SCHEMA,
        supports_response=optional,
    )
    register(
        DOMAIN,
        SERVICE_MARK_DONE,
        mark_done,
        schema=MARK_DONE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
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

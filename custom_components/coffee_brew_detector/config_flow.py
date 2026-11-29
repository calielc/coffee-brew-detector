"""Config flow: pick the power sensor; read a Shelly plug directly when possible.

Options: record a new profile (a dialog for the record_profile fields), or change the readings.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import aiohttp
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import voluptuous as vol

from . import COUNTERS
from .const import (
    ATTR_BREWING,
    ATTR_COUNTERS,
    ATTR_MIN_POWER,
    ATTR_PROFILE,
    ATTR_SETTLE_TIME,
    ATTR_TIMEOUT,
    CONF_PLUG_HOST,
    CONF_POLL_SECONDS,
    CONF_POWER_ENTITY,
    DEFAULT_NAME,
    DEFAULT_POLL_SECONDS,
    DOMAIN,
)
from .engine import DEFAULT_TIMEOUT_S, read_plug


def detect_plug_host(hass: HomeAssistant, entity_id: str) -> str | None:
    """Host of the Shelly plug behind a power entity, if there is one."""
    entity = er.async_get(hass).async_get(entity_id)
    if not entity or not entity.device_id:
        return None
    device = dr.async_get(hass).async_get(entity.device_id)
    if not device or "shelly" not in (device.manufacturer or "").lower():
        return None
    url = device.configuration_url or ""
    return urlparse(url).hostname if url else None


def _poll_schema(host: str | None, seconds: int) -> vol.Schema:
    return vol.Schema(
        {
            vol.Optional(CONF_PLUG_HOST, description={"suggested_value": host}): str,
            vol.Required(CONF_POLL_SECONDS, default=seconds): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.5, max=10, step=0.5, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="s"
                )
            ),
        }
    )


async def _plug_ok(hass: HomeAssistant, host: str) -> bool:
    try:
        await read_plug(async_get_clientsession(hass), host)
    except (aiohttp.ClientError, KeyError, ValueError, TimeoutError):
        return False
    return True


class CoffeeBrewDetectorConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_POWER_ENTITY])
            self._abort_if_unique_id_configured()
            self._data = user_input
            return await self.async_step_poll()
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=DEFAULT_NAME): str,
                vol.Required(CONF_POWER_ENTITY): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="sensor", device_class="power")
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    async def async_step_poll(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = (user_input.get(CONF_PLUG_HOST) or "").strip()
            if host and not await _plug_ok(self.hass, host):
                errors[CONF_PLUG_HOST] = "cannot_connect"
            else:
                return self.async_create_entry(
                    title=self._data[CONF_NAME],
                    data={
                        **self._data,
                        CONF_PLUG_HOST: host,
                        CONF_POLL_SECONDS: float(user_input[CONF_POLL_SECONDS]),
                    },
                )
        host = detect_plug_host(self.hass, self._data[CONF_POWER_ENTITY])
        return self.async_show_form(
            step_id="poll",
            data_schema=_poll_schema(host, DEFAULT_POLL_SECONDS),
            errors=errors,
            description_placeholders={"detected": host or "none"},
        )

    @staticmethod
    @callback
    def async_get_options_flow(entry: ConfigEntry) -> OptionsFlow:
        return CoffeeBrewDetectorOptionsFlow()


def _seconds(max_s: int) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=1, max=max_s, step=1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="s"
        )
    )


def _counters_selector(counters: list[str]) -> selector.ObjectSelector:
    """A list of rows, each a counter (pick one or type a new name) and how much one wave adds to it."""
    return selector.ObjectSelector(
        selector.ObjectSelectorConfig(
            multiple=True,
            label_field="counter",
            description_field="amount",
            fields={
                "counter": {
                    "label": "Counter",
                    "required": True,
                    "selector": selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=counters, custom_value=True, sort=True, mode=selector.SelectSelectorMode.DROPDOWN
                        )
                    ),
                },
                "amount": {
                    "label": "Amount",
                    "required": True,
                    "default": 1,
                    "selector": selector.NumberSelector(
                        selector.NumberSelectorConfig(min=1, max=10, step=1, mode=selector.NumberSelectorMode.BOX)
                    ),
                },
            },
        )
    )


def counters_from_rows(rows: list[dict[str, Any]] | None) -> dict[str, int] | None:
    """The rows of the Counters field as {counter: amount}; None when there are none.

    Raises ValueError for a row without a counter, a counter given twice, or an amount outside 1-10.
    """
    if not rows:
        return None
    counters: dict[str, int] = {}
    for row in rows:
        name = str(row.get("counter") or "").strip()
        if not name or name in counters:
            raise ValueError("empty or repeated counter")
        amount = row.get("amount", 1)
        if isinstance(amount, bool) or float(amount) != int(float(amount)):
            raise ValueError("amount is not a whole number")
        counters[name] = int(float(amount))
    try:
        return COUNTERS(counters)
    except vol.Invalid as err:
        raise ValueError(str(err)) from err


def _record_schema(profiles: list[str], counters: list[str]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(ATTR_PROFILE): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=profiles, custom_value=True, sort=True, mode=selector.SelectSelectorMode.DROPDOWN
                )
            ),
            vol.Required(ATTR_BREWING, default=False): selector.BooleanSelector(),
            vol.Optional(ATTR_COUNTERS): _counters_selector(counters),
            vol.Required(ATTR_TIMEOUT, default=int(DEFAULT_TIMEOUT_S)): _seconds(3600),
            vol.Optional(ATTR_SETTLE_TIME): _seconds(3600),
            vol.Optional(ATTR_MIN_POWER): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0, max=5000, step=1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="W"
                )
            ),
        }
    )


class CoffeeBrewDetectorOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=["record_profile", "readings"])

    async def async_step_record_profile(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        engine = getattr(self.config_entry, "runtime_data", None)
        if engine is None:
            return self.async_abort(reason="not_loaded")
        errors: dict[str, str] = {}
        if user_input is not None:
            name = str(user_input[ATTR_PROFILE]).strip()
            counters = None
            try:
                counters = counters_from_rows(user_input.get(ATTR_COUNTERS))
            except (TypeError, ValueError):
                errors[ATTR_COUNTERS] = "invalid_counters"
            if not name:
                errors[ATTR_PROFILE] = "no_name"
            if not engine.detecting:
                errors["base"] = "paused"
            if not errors:
                settle = user_input.get(ATTR_SETTLE_TIME)
                min_power = user_input.get(ATTR_MIN_POWER)
                engine.record_profile(
                    name,
                    bool(user_input[ATTR_BREWING]),
                    timeout_s=float(user_input[ATTR_TIMEOUT]),
                    settle_s=None if settle is None else float(settle),
                    min_power_w=None if min_power is None else float(min_power),
                    counters=counters,
                )
                return self.async_abort(reason="recording", description_placeholders={"profile": name})
        schema = _record_schema(list(engine.profiles), sorted(engine.counter_names()))
        if user_input is not None:
            schema = self.add_suggested_values_to_schema(schema, user_input)
        return self.async_show_form(step_id="record_profile", data_schema=schema, errors=errors)

    async def async_step_readings(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        current = {**self.config_entry.data, **self.config_entry.options}
        errors: dict[str, str] = {}
        if user_input is not None:
            host = (user_input.get(CONF_PLUG_HOST) or "").strip()
            if host and not await _plug_ok(self.hass, host):
                errors[CONF_PLUG_HOST] = "cannot_connect"
            else:
                return self.async_create_entry(
                    data={CONF_PLUG_HOST: host, CONF_POLL_SECONDS: float(user_input[CONF_POLL_SECONDS])}
                )
        return self.async_show_form(
            step_id="readings",
            data_schema=_poll_schema(current.get(CONF_PLUG_HOST), current.get(CONF_POLL_SECONDS, DEFAULT_POLL_SECONDS)),
            errors=errors,
        )

"""Config flow: pick the power sensor; read a Shelly plug directly when possible."""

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

from .const import (
    CONF_PLUG_HOST,
    CONF_POLL_SECONDS,
    CONF_POWER_ENTITY,
    DEFAULT_NAME,
    DEFAULT_POLL_SECONDS,
    DOMAIN,
)
from .engine import read_plug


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


class CoffeeBrewDetectorOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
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
            step_id="init",
            data_schema=_poll_schema(current.get(CONF_PLUG_HOST), current.get(CONF_POLL_SECONDS, DEFAULT_POLL_SECONDS)),
            errors=errors,
        )

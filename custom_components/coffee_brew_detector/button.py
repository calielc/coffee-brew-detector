"""Reset filter: a new water filter went in."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import CoffeeConfigEntry
from .entity import CoffeeEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: CoffeeConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([ResetFilterButton(entry.runtime_data, "reset_filter")])


class ResetFilterButton(CoffeeEntity, ButtonEntity):
    async def async_press(self) -> None:
        self.engine.reset_filter()

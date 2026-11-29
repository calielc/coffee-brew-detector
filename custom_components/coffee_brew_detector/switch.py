"""Detection: turn off to pause detection (for example while descaling), on to resume."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import CoffeeConfigEntry
from .entity import CoffeeEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: CoffeeConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([DetectionSwitch(entry.runtime_data, "detection")])


class DetectionSwitch(CoffeeEntity, SwitchEntity):
    @property
    def is_on(self) -> bool:
        return self.engine.detecting

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.engine.set_detecting(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.engine.set_detecting(False)

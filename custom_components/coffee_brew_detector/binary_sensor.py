"""Replace filter: on when the water filter reached its drink or day limit."""

from __future__ import annotations

import time

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import CoffeeConfigEntry
from .entity import CoffeeEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: CoffeeConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([ReplaceFilterSensor(entry.runtime_data, "replace_filter")])


class ReplaceFilterSensor(CoffeeEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    @property
    def is_on(self) -> bool:
        return self.engine.water_filter.due(time.time())

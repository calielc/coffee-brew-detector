"""Filter expired: on once the water filter is past its expiry date."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import CoffeeConfigEntry
from .entity import CoffeeEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: CoffeeConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([FilterExpiredSensor(entry.runtime_data, "filter_expired")])


class FilterExpiredSensor(CoffeeEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    @property
    def is_on(self) -> bool:
        return self.engine.water_filter.expired(dt_util.now().date())

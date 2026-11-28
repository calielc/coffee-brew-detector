"""Filter lifetime: how many days a water filter lasts."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import CoffeeConfigEntry
from .entity import CoffeeEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: CoffeeConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([FilterLifetimeNumber(entry.runtime_data, "filter_lifetime")])


class FilterLifetimeNumber(CoffeeEntity, NumberEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 1
    _attr_native_max_value = 730
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.DAYS

    @property
    def native_value(self) -> int:
        return self.engine.water_filter.lifetime_days

    async def async_set_native_value(self, value: float) -> None:
        self.engine.set_filter_lifetime(int(value))

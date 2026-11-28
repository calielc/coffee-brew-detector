"""Water filter limits: drinks per filter and days per filter (0 = no limit)."""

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
    engine = entry.runtime_data
    async_add_entities([FilterLimitNumber(engine, "filter_limit"), FilterMaxDaysNumber(engine, "filter_max_days")])


class _FilterNumber(CoffeeEntity, NumberEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_step = 1


class FilterLimitNumber(_FilterNumber):
    _attr_native_max_value = 2000
    _attr_native_unit_of_measurement = "drinks"

    @property
    def native_value(self) -> int:
        return self.engine.water_filter.limit

    async def async_set_native_value(self, value: float) -> None:
        self.engine.set_filter_limits(limit=int(value))


class FilterMaxDaysNumber(_FilterNumber):
    _attr_native_max_value = 730
    _attr_native_unit_of_measurement = UnitOfTime.DAYS

    @property
    def native_value(self) -> int:
        return self.engine.water_filter.max_days

    async def async_set_native_value(self, value: float) -> None:
        self.engine.set_filter_limits(max_days=int(value))

"""<Task> interval: days until a maintenance task (filter, descaling) is due again."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import CoffeeConfigEntry
from .engine import CoffeeEngine
from .entity import CoffeeEntity
from .maintenance import TASKS


async def async_setup_entry(
    hass: HomeAssistant, entry: CoffeeConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([IntervalNumber(entry.runtime_data, task) for task in TASKS])


class IntervalNumber(CoffeeEntity, NumberEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 1
    _attr_native_max_value = 730
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.DAYS

    def __init__(self, engine: CoffeeEngine, task: str) -> None:
        super().__init__(engine, f"{task}_interval")
        self.task = task

    @property
    def native_value(self) -> int:
        return self.engine.tasks[self.task].interval_days

    async def async_set_native_value(self, value: float) -> None:
        self.engine.set_interval(self.task, int(value))

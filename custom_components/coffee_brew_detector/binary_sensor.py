"""<Task> overdue: on from the day a maintenance task (filter, descaling) is due."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import CoffeeConfigEntry
from .engine import CoffeeEngine
from .entity import CoffeeEntity
from .maintenance import TASKS


async def async_setup_entry(
    hass: HomeAssistant, entry: CoffeeConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([OverdueSensor(entry.runtime_data, task) for task in TASKS])


class OverdueSensor(CoffeeEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, engine: CoffeeEngine, task: str) -> None:
        super().__init__(engine, f"{task}_overdue")
        self.task = task

    @property
    def is_on(self) -> bool:
        return self.engine.tasks[self.task].overdue(dt_util.now().date())

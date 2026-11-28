"""<Task> mark done: a maintenance task (filter, descaling) was done today."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import CoffeeConfigEntry
from .engine import CoffeeEngine
from .entity import CoffeeEntity
from .maintenance import TASKS


async def async_setup_entry(
    hass: HomeAssistant, entry: CoffeeConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([MarkDoneButton(entry.runtime_data, task) for task in TASKS])


class MarkDoneButton(CoffeeEntity, ButtonEntity):
    def __init__(self, engine: CoffeeEngine, task: str) -> None:
        super().__init__(engine, f"{task}_mark_done")
        self.task = task

    async def async_press(self) -> None:
        self.engine.mark_done(self.task)

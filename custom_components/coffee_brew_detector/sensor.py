"""Status, last recognised profile, and one counter per counter name."""

from __future__ import annotations

from datetime import date

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import slugify

from . import CoffeeConfigEntry
from .detector import drink_counters
from .engine import CoffeeEngine
from .entity import CoffeeEntity
from .maintenance import TASKS


async def async_setup_entry(
    hass: HomeAssistant, entry: CoffeeConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    engine = entry.runtime_data
    async_add_entities(
        [
            StatusSensor(engine, "status"),
            ProfileSensor(engine, "profile"),
            *(TaskDateSensor(engine, task, "last_done") for task in TASKS),
            *(TaskDateSensor(engine, task, "due") for task in TASKS),
        ]
    )
    known: dict[str, ProfileCounter] = {}

    @callback
    def add_counter(name: str) -> None:
        if name in known:
            return
        known[name] = ProfileCounter(engine, name)
        async_add_entities([known[name]])

    @callback
    def remove_counter(name: str) -> None:
        counter = known.pop(name, None)
        if counter is not None and counter.entity_id:
            er.async_get(hass).async_remove(counter.entity_id)

    for name in sorted(engine.counter_names()):
        add_counter(name)
    entry.async_on_unload(engine.add_profile_listener(add_counter))
    entry.async_on_unload(engine.add_profile_removed_listener(remove_counter))


class StatusSensor(CoffeeEntity, SensorEntity):
    """What the integration is doing: idle, detecting, recording or paused."""

    @property
    def native_value(self) -> str:
        e = self.engine
        if not e.detecting:
            return "paused"
        if e.learning:
            return "recording"
        if e.detector.active:
            return "detecting"
        return "idle"

    @property
    def extra_state_attributes(self) -> dict:
        e = self.engine
        return {
            "recording_profile": e.learning.profile if e.learning else None,
            "recording_step": e.learning.phase if e.learning else None,
            "reading_source": e.source,
            "idle_max_w": e.idle_max_w,
            "start_threshold_w": e.detector.start_w,
            "quiet_s": e.detector.quiet_s,
        }


class ProfileSensor(CoffeeEntity, SensorEntity):
    """The last recognised profile. It changes as soon as a wave in progress can only be one profile."""

    _unrecorded_attributes = frozenset({"curve"})

    @property
    def native_value(self) -> str | None:
        return self.engine.current_profile

    @property
    def extra_state_attributes(self) -> dict:
        e = self.engine
        attrs: dict = {
            "profiles": {
                n: {
                    "brewing": p.brewing,
                    "drinkable": p.brewing,  # old name of brewing
                    "counters": p.amounts,
                    "examples": len(p.examples),
                    "examples_with_curve": sum(1 for ex in p.examples if ex.get("curve")),
                    "min_peak_w": p.min_peak_w,
                }
                for n, p in e.profiles.items()
            },
        }
        wave = e.last_wave
        if wave is not None:
            attrs |= {
                "last_wave_profile": wave.profile,
                "match_distance": wave.distance,
                "started": wave.started,
                **wave.features,
                "curve": wave.curve,
            }
        return attrs


class ProfileCounter(CoffeeEntity, SensorEntity):
    """Lifetime count of one counter (a profile's own, or one that several profiles add to)."""

    _attr_native_unit_of_measurement = "times"
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, engine: CoffeeEngine, name: str) -> None:
        super().__init__(engine, f"count_{slugify(name)}")
        self._attr_translation_key = None
        self._attr_name = name
        self.counter = name

    def _profiles(self) -> list:
        return [p for p in self.engine.profiles.values() if self.counter in p.amounts]

    @property
    def available(self) -> bool:
        return bool(self._profiles()) or self.counter in self.engine.counts_total

    @property
    def icon(self) -> str:
        return "mdi:coffee" if self.counter in drink_counters(self.engine.profiles) else "mdi:counter"

    @property
    def native_value(self) -> int:
        return self.engine.counts_total.get(self.counter, 0)

    @property
    def extra_state_attributes(self) -> dict:
        profiles = self._profiles()
        return {
            "drinkable": self.counter in drink_counters(self.engine.profiles),
            "profiles": {p.name: p.amounts[self.counter] for p in profiles},
        }


class TaskDateSensor(CoffeeEntity, SensorEntity):
    """<Task> last done / <Task> due, for a maintenance task (filter, descaling)."""

    _attr_device_class = SensorDeviceClass.DATE

    def __init__(self, engine: CoffeeEngine, task: str, which: str) -> None:
        super().__init__(engine, f"{task}_{which}")
        self.task, self.which = task, which

    @property
    def native_value(self) -> date | None:
        task = self.engine.tasks[self.task]
        return task.last_done if self.which == "last_done" else task.due

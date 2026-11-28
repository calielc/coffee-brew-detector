"""Profile of the last wave, and one counter per recorded profile."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import slugify

from . import CoffeeConfigEntry
from .engine import CoffeeEngine
from .entity import CoffeeEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: CoffeeConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    engine = entry.runtime_data
    async_add_entities([ProfileSensor(engine, "profile")])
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

    for name in sorted(set(engine.profiles) | set(engine.counts_total)):
        add_counter(name)
    entry.async_on_unload(engine.add_profile_listener(add_counter))
    entry.async_on_unload(engine.add_profile_removed_listener(remove_counter))


class ProfileSensor(CoffeeEntity, SensorEntity):
    _unrecorded_attributes = frozenset({"curve"})

    @property
    def native_value(self) -> str | None:
        e = self.engine
        if e.learning:
            return e.learning.phase
        if e.detector.active:
            return "detecting"
        return "idle"  # the last wave's profile is in the last_profile attribute

    @property
    def extra_state_attributes(self) -> dict:
        e = self.engine
        attrs: dict = {
            "detection": "on" if e.detecting else "paused",
            "detecting_profile": e.learning.profile if e.learning else None,
            "last_profiles": e.recent_profiles(),
            "reading_source": e.source,
            "idle_max_w": e.idle_max_w,
            "start_threshold_w": e.detector.start_w,
            "quiet_s": e.detector.quiet_s,
            "profiles": {
                n: {
                    "drinkable": p.drink,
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
                "last_profile": wave.profile,
                "match_distance": wave.distance,
                "started": wave.started,
                **wave.features,
                "curve": wave.curve,
            }
        return attrs


class ProfileCounter(CoffeeEntity, SensorEntity):
    """Lifetime count of this profile."""

    _attr_native_unit_of_measurement = "times"
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, engine: CoffeeEngine, name: str) -> None:
        super().__init__(engine, f"count_{slugify(name)}")
        self._attr_translation_key = None
        self._attr_name = name
        self.profile = name

    @property
    def available(self) -> bool:
        return self.profile in self.engine.profiles or self.profile in self.engine.counts_total

    @property
    def icon(self) -> str:
        p = self.engine.profiles.get(self.profile)
        return "mdi:coffee" if p and p.drink else "mdi:counter"

    @property
    def native_value(self) -> int:
        return self.engine.counts_total.get(self.profile, 0)

    @property
    def extra_state_attributes(self) -> dict:
        p = self.engine.profiles.get(self.profile)
        return {
            "drinkable": bool(p and p.drink),
            "examples": len(p.examples) if p else 0,
        }

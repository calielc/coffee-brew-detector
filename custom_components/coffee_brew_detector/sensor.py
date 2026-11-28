"""Profile of the last wave, and one counter per recorded profile."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.core import HomeAssistant, callback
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
    known: set[str] = set()

    @callback
    def add_counter(name: str) -> None:
        if name in known:
            return
        known.add(name)
        async_add_entities([ProfileCounter(engine, name)])

    for name in sorted(engine.profiles):
        add_counter(name)
    entry.async_on_unload(engine.add_profile_listener(add_counter))


class ProfileSensor(CoffeeEntity, SensorEntity):
    _unrecorded_attributes = frozenset({"curve"})

    @property
    def native_value(self) -> str | None:
        e = self.engine
        if e.recording:
            return "recording"
        if e.detector.active:
            return "detecting"
        if e.last_wave is None:
            return None
        return e.last_wave.profile or "unknown"

    @property
    def extra_state_attributes(self) -> dict:
        e = self.engine
        attrs: dict = {
            "detection": "on" if e.detecting else "paused",
            "recording": e.recording,
            "waves_recorded": len(e.recorded),
            "reading_source": e.source,
            "profiles": {n: {"drinkable": p.drink, "examples": len(p.examples)} for n, p in e.profiles.items()},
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
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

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

"""Runtime engine: reads power, detects waves, matches profiles, keeps counters."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timedelta
import logging
import time

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store

from .const import (
    CONF_PLUG_HOST,
    CONF_POLL_SECONDS,
    CONF_POWER_ENTITY,
    DEFAULT_POLL_SECONDS,
    DOMAIN,
    STORAGE_VERSION,
    WAVE_LOG_SIZE,
)
from .detector import Profile, Wave, WaveDetector, is_drink, match, wave_features

_LOGGER = logging.getLogger(__name__)

DRINK_EVENT = f"{DOMAIN}_drink"


async def read_plug(session: aiohttp.ClientSession, host: str) -> float:
    """Read watts straight from a Shelly plug (gen 1 or gen 2+)."""
    timeout = aiohttp.ClientTimeout(total=2)
    try:
        async with session.get(f"http://{host}/meter/0", timeout=timeout) as resp:
            if resp.status == 200:
                return float((await resp.json(content_type=None))["power"])
    except (aiohttp.ClientError, KeyError, ValueError, TimeoutError):
        pass
    async with session.get(f"http://{host}/rpc/Switch.GetStatus?id=0", timeout=timeout) as resp:
        resp.raise_for_status()
        return float((await resp.json(content_type=None))["apower"])


class CoffeeEngine:
    """One coffee maker."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        data = {**entry.data, **entry.options}
        self.power_entity: str = data[CONF_POWER_ENTITY]
        self.plug_host: str | None = data.get(CONF_PLUG_HOST) or None
        self.poll_seconds: float = float(data.get(CONF_POLL_SECONDS, DEFAULT_POLL_SECONDS))
        self._store: Store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.detector = WaveDetector()
        self.profiles: dict[str, Profile] = {}
        self.waves: list[dict] = []
        self.counts_total: dict[str, int] = {}
        self.last_wave: Wave | None = None
        self.recording = False
        self.recorded: list[Wave] = []
        self.source = "entity"
        self._listeners: list[Callable[[], None]] = []
        self._profile_listeners: list[Callable[[str], None]] = []
        self._poll_failures = 0
        self._busy = False
        self.detecting = True

    # ---- listeners -------------------------------------------------------

    def add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(cb)
        return lambda: self._listeners.remove(cb)

    def add_profile_listener(self, cb: Callable[[str], None]) -> Callable[[], None]:
        self._profile_listeners.append(cb)
        return lambda: self._profile_listeners.remove(cb)

    def _notify(self) -> None:
        for cb in list(self._listeners):
            cb()

    # ---- lifecycle -------------------------------------------------------

    async def async_start(self) -> None:
        stored = await self._store.async_load() or {}
        self.profiles = {
            name: Profile(name=name, drink=p["drink"], examples=p["examples"])
            for name, p in stored.get("profiles", {}).items()
        }
        self.waves = stored.get("waves", [])
        self.counts_total = stored.get("counts_total", {})
        if self.waves:
            self.last_wave = Wave(**self.waves[-1])

        unsub = self.entry.async_on_unload
        if self.plug_host:
            self.source = "plug"
            unsub(
                async_track_time_interval(
                    self.hass, self._async_poll, timedelta(seconds=self.poll_seconds)
                )
            )
        unsub(
            async_track_state_change_event(
                self.hass, [self.power_entity], self._async_entity_changed
            )
        )
        unsub(async_track_time_interval(self.hass, self._async_tick, timedelta(seconds=5)))

    async def async_stop(self) -> None:
        await self._store.async_save(self._data())

    # ---- sampling --------------------------------------------------------

    async def _async_poll(self, _now: datetime) -> None:
        if self._busy:
            return
        self._busy = True
        try:
            watts = await read_plug(async_get_clientsession(self.hass), self.plug_host)
        except (aiohttp.ClientError, KeyError, ValueError, TimeoutError) as err:
            self._poll_failures += 1
            if self._poll_failures == 10:
                _LOGGER.warning("Plug %s not answering (%s); using %s", self.plug_host, err, self.power_entity)
                self.source = "entity"
                self._notify()
            return
        finally:
            self._busy = False
        if self._poll_failures >= 10:
            _LOGGER.info("Plug %s answering again", self.plug_host)
            self.source = "plug"
            self._notify()
        self._poll_failures = 0
        self.sample(time.time(), watts)

    @callback
    def _async_entity_changed(self, event: Event[EventStateChangedData]) -> None:
        if self.source == "plug":
            return
        state = event.data["new_state"]
        if state is None:
            return
        try:
            watts = float(state.state)
        except ValueError:
            return
        self.sample(state.last_updated.timestamp(), watts)

    @callback
    def _async_tick(self, _now: datetime) -> None:
        if not self.detecting:
            return
        wave = self.detector.flush(time.time())
        if wave:
            self._handle(wave)

    @callback
    def sample(self, ts: float, watts: float) -> None:
        if not self.detecting:
            return
        was_active = self.detector.active
        for wave in (self.detector.flush(ts), self.detector.feed(ts, watts)):
            if wave:
                self._handle(wave)
        if self.detector.active != was_active:
            self._notify()

    # ---- waves -----------------------------------------------------------

    def _handle(self, wave: Wave) -> None:
        match(wave, self.profiles)
        if self.recording:
            wave.source = "recording"
            self.recorded.append(wave)
        elif wave.profile:
            self._count(wave, wave.profile)
        self.last_wave = wave
        self._log(wave)
        self._save()
        self._notify()

    def _count(self, wave: Wave, name: str, announce: bool = True) -> None:
        new_name = name not in self.counts_total
        self.counts_total[name] = self.counts_total.get(name, 0) + 1
        wave.counted = name
        if new_name:
            for cb in list(self._profile_listeners):
                cb(name)
        if announce and is_drink(wave, self.profiles):
            self.hass.bus.async_fire(
                DRINK_EVENT,
                {
                    "entry_id": self.entry.entry_id,
                    "profile": name,
                    "count": self.counts_total[name],
                    "energy_wh": wave.features["energy_wh"],
                    "duration_s": wave.features["duration_s"],
                },
            )

    def _uncount(self, wave: Wave) -> None:
        name = wave.counted
        if not name:
            return
        if self.counts_total.get(name, 0) > 0:
            self.counts_total[name] -= 1
        wave.counted = None

    def _log(self, wave: Wave) -> None:
        self.waves = [w for w in self.waves if w["id"] != wave.id]
        self.waves.append(wave.as_dict())
        del self.waves[:-WAVE_LOG_SIZE]

    # ---- recording and labels -------------------------------------------

    def start_recording(self) -> None:
        self.recording = True
        self.recorded = []
        self._notify()

    def stop_recording(self) -> None:
        self.recording = False
        self._notify()

    def label(self, profile: str, drink: bool | None) -> dict:
        """Teach a profile from the recording (or the last wave).

        A recording keeps only its main wave (the one with the most energy) as
        the example; other waves in it, such as a preheat before a brew, stay
        unlabelled so they do not teach the profile the wrong shape.
        """
        if self.recording:
            wave = self.detector.close_now()
            if wave:
                self._handle(wave)
        if self.recorded:
            main = max(self.recorded, key=lambda w: w.features["energy_wh"])
            ignored = [w for w in self.recorded if w is not main]
        elif self.last_wave:
            main, ignored = self.last_wave, []
        else:
            self.recording = False
            self._notify()
            return {"waves_labelled": 0}
        p = self.profiles.get(profile)
        if p is None:
            p = Profile(name=profile, drink=True if drink is None else drink)
            self.profiles[profile] = p
            for cb in list(self._profile_listeners):
                cb(profile)
        elif drink is not None:
            p.drink = drink
        p.examples.append(dict(main.features))
        was_counted = main.counted is not None
        self._uncount(main)
        main.profile, main.source, main.distance = profile, "label", 0.0
        self._count(main, profile, announce=not was_counted)
        self._log(main)
        for w in ignored:
            w.source = "recording-extra"
            self._log(w)
        self.recorded = []
        self.recording = False
        self._save()
        self._notify()
        return {
            "waves_labelled": 1,
            "profile": profile,
            "waves_ignored": len(ignored),
            "example": dict(main.features),
        }

    def set_detecting(self, on: bool) -> None:
        """Pause or resume detection. A wave in progress is dropped on pause."""
        self.detecting = on
        if not on:
            self.detector = WaveDetector()
        self._notify()

    def remove_last_count(self, profile: str | None = None) -> dict | None:
        """Undo the most recent count (of one profile, if given).

        The wave stays in the log, marked as removed, so it is not counted again.
        Returns the wave that was uncounted, or None when there is nothing to undo.
        """
        for logged in reversed(self.waves):
            name = logged.get("counted")
            if not name or (profile and name != profile):
                continue
            if self.counts_total.get(name, 0) > 0:
                self.counts_total[name] -= 1
            logged["counted"] = None
            logged["source"] = "removed"
            if self.last_wave and self.last_wave.id == logged["id"]:
                self.last_wave.counted = None
                self.last_wave.source = "removed"
            self._save()
            self._notify()
            return {
                "profile": name,
                "count": self.counts_total.get(name, 0),
                "wave_started": logged["started"],
                "wave": dict(logged["features"]),
            }
        return None

    def delete_profile(self, profile: str) -> bool:
        if self.profiles.pop(profile, None) is None:
            return False
        self._save()
        self._notify()
        return True

    # ---- counters --------------------------------------------------------

    # ---- storage ---------------------------------------------------------

    def _data(self) -> dict:
        return {
            "profiles": {n: asdict(p) for n, p in self.profiles.items()},
            "waves": self.waves,
            "counts_total": self.counts_total,
        }

    def _save(self) -> None:
        self._store.async_delay_save(self._data, 10)


__all__ = ["CoffeeEngine", "read_plug", "wave_features"]

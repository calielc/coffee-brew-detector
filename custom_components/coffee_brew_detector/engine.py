"""Runtime engine: reads power, detects waves, matches profiles, keeps counters."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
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
from .detector import (
    SINCE_PREV_CAP_S,
    START_W,
    Profile,
    Wave,
    WaveDetector,
    export_profile,
    import_profile_data,
    is_drink,
    match,
    quiet_seconds,
    start_threshold,
)

_LOGGER = logging.getLogger(__name__)

DRINK_EVENT = f"{DOMAIN}_drink"
DETECT_PROFILE_EVENT = f"{DOMAIN}_detect_profile"

IDLE_CONFIRM_S = 5.0  # detect_profile: idle must hold this long before waiting for the wave
DEFAULT_TIMEOUT_S = 60.0  # detect_profile: give up when no wave starts within this time

PHASE_WAITING_FOR_IDLE = "waiting_for_idle"
PHASE_WAITING_FOR_WAVE = "waiting_for_wave"
PHASE_RECORDING = "recording"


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


@dataclass
class Learning:
    """A detect_profile run in progress."""

    profile: str
    drink: bool
    timeout_s: float = DEFAULT_TIMEOUT_S
    settle_s: float | None = None  # None = the detector's learned quiet time
    min_power_w: float | None = None  # None = no minimum while learning
    phase: str = PHASE_WAITING_FOR_IDLE
    idle_since: float | None = None
    idle_max_w: float = 0.0
    deadline: float | None = None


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
        self.idle_max_w: float | None = None
        self.last_wave: Wave | None = None
        self.learning: Learning | None = None
        self.source = "entity"
        self._listeners: list[Callable[[], None]] = []
        self._profile_listeners: list[Callable[[str], None]] = []
        self._profile_removed_listeners: list[Callable[[str], None]] = []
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

    def add_profile_removed_listener(self, cb: Callable[[str], None]) -> Callable[[], None]:
        self._profile_removed_listeners.append(cb)
        return lambda: self._profile_removed_listeners.remove(cb)

    def _notify(self) -> None:
        for cb in list(self._listeners):
            cb()

    # ---- lifecycle -------------------------------------------------------

    async def async_start(self) -> None:
        stored = await self._store.async_load() or {}
        self.profiles = {
            name: Profile(
                name=name,
                drink=p["drink"],
                examples=p["examples"],
                min_power_w=p.get("min_power_w"),
                settle_s=p.get("settle_s"),
            )
            for name, p in stored.get("profiles", {}).items()
        }
        for p in self.profiles.values():  # examples saved before the cap was lowered
            for ex in p.examples:
                ex["since_prev_s"] = min(ex.get("since_prev_s", SINCE_PREV_CAP_S), SINCE_PREV_CAP_S)
        self.waves = stored.get("waves", [])
        self.counts_total = stored.get("counts_total", {})
        self.idle_max_w = stored.get("idle_max_w")
        if self.waves:
            self.last_wave = Wave(**self.waves[-1])
        self.detector = self._new_detector()

        unsub = self.entry.async_on_unload
        if self.plug_host:
            self.source = "plug"
            unsub(async_track_time_interval(self.hass, self._async_poll, timedelta(seconds=self.poll_seconds)))
        unsub(async_track_state_change_event(self.hass, [self.power_entity], self._async_entity_changed))
        unsub(async_track_time_interval(self.hass, self._async_tick, timedelta(seconds=1)))

    async def async_stop(self) -> None:
        await self._store.async_save(self._data())

    def _new_detector(self) -> WaveDetector:
        return WaveDetector(start_w=start_threshold(self.idle_max_w), quiet_s=quiet_seconds(self.profiles))

    def _retune(self) -> None:
        """Apply the learned idle level and valley length to the running detector."""
        self.detector.start_w = start_threshold(self.idle_max_w)
        self.detector.quiet_s = quiet_seconds(self.profiles)
        if self.learning and self.learning.settle_s is not None:
            self.detector.quiet_s = self.learning.settle_s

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
        now = time.time()
        self._check_timeout(now)
        wave = self.detector.flush(now)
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
        if self.learning:
            self._learning_sample(ts, watts)
        if self.detector.active != was_active:
            self._notify()

    # ---- detect_profile --------------------------------------------------

    def detect_profile(
        self,
        profile: str,
        drink: bool,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        settle_s: float | None = None,
        min_power_w: float | None = None,
    ) -> None:
        """Learn a profile: wait for idle, record the next wave, stop by itself.

        timeout_s: how long to wait for the action once idle is confirmed.
        settle_s: how long the machine must be idle after the wave before it is saved.
        min_power_w: waves that peak lower are not learned, and later not counted as this profile.
        """
        self.learning = Learning(
            profile=profile, drink=drink, timeout_s=timeout_s, settle_s=settle_s, min_power_w=min_power_w
        )
        self._retune()
        self._notify()

    def cancel_detect_profile(self) -> bool:
        if self.learning is None:
            return False
        self._finish_learning("cancelled")
        return True

    def _learning_sample(self, ts: float, watts: float) -> None:
        learn = self.learning
        if learn.phase == PHASE_WAITING_FOR_IDLE:
            if self.detector.active or watts >= max(START_W, self.detector.start_w):
                learn.idle_since, learn.idle_max_w = None, 0.0
                return
            learn.idle_since = learn.idle_since or ts
            learn.idle_max_w = max(learn.idle_max_w, watts)
            if ts - learn.idle_since >= IDLE_CONFIRM_S:
                self.idle_max_w = learn.idle_max_w
                self._retune()
                learn.phase, learn.deadline = PHASE_WAITING_FOR_WAVE, ts + learn.timeout_s
                self._notify()
        elif learn.phase == PHASE_WAITING_FOR_WAVE and self.detector.active:
            learn.phase = PHASE_RECORDING
            self._notify()

    def _check_timeout(self, now: float) -> None:
        learn = self.learning
        if learn and learn.phase == PHASE_WAITING_FOR_WAVE and learn.deadline and now >= learn.deadline:
            self._finish_learning("timeout")

    def _learn(self, wave: Wave) -> None:
        learn = self.learning
        p = self.profiles.get(learn.profile)
        new = p is None
        if new:
            p = Profile(name=learn.profile, drink=learn.drink)
            self.profiles[learn.profile] = p
        p.drink = learn.drink
        if learn.min_power_w is not None:
            p.min_power_w = learn.min_power_w
        if learn.settle_s is not None:
            p.settle_s = learn.settle_s
        p.examples.append(dict(wave.features))
        wave.profile, wave.source, wave.distance = learn.profile, "learned", 0.0
        if new:
            for cb in list(self._profile_listeners):
                cb(learn.profile)
        self._count(wave, learn.profile)
        self._finish_learning("saved", wave)

    def _finish_learning(self, result: str, wave: Wave | None = None) -> None:
        learn, self.learning = self.learning, None
        data = {"entry_id": self.entry.entry_id, "profile": learn.profile, "result": result}
        if wave is not None:
            data |= {"examples": len(self.profiles[learn.profile].examples), "features": dict(wave.features)}
        self.hass.bus.async_fire(DETECT_PROFILE_EVENT, data)
        self._retune()
        self._save()
        self._notify()

    # ---- waves -----------------------------------------------------------

    def _handle(self, wave: Wave) -> None:
        match(wave, self.profiles)
        learn = self.learning
        too_small = learn and learn.min_power_w is not None and wave.features["peak_w"] < learn.min_power_w
        if learn and learn.phase == PHASE_RECORDING and too_small:
            learn.phase = PHASE_WAITING_FOR_WAVE  # not the action; keep waiting until the timeout
        if learn and learn.phase == PHASE_RECORDING:
            self._learn(wave)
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

    # ---- labels and profiles ---------------------------------------------

    def label(self, profile: str, drink: bool | None) -> dict | None:
        """Teach a profile from the last wave. Returns None when there is no wave yet."""
        wave = self.last_wave
        if wave is None:
            return None
        p = self.profiles.get(profile)
        new = p is None
        if new:
            p = Profile(name=profile, drink=True if drink is None else drink)
            self.profiles[profile] = p
        elif drink is not None:
            p.drink = drink
        p.examples.append(dict(wave.features))
        if new:
            for cb in list(self._profile_listeners):
                cb(profile)
        was_counted = wave.counted is not None
        self._uncount(wave)
        wave.profile, wave.source, wave.distance = profile, "label", 0.0
        self._count(wave, profile, announce=not was_counted)
        self._log(wave)
        self._retune()
        self._save()
        self._notify()
        return {"profile": profile, "examples": len(p.examples), "example": dict(wave.features)}

    def set_count(self, profile: str, count: int) -> dict | None:
        """Set a profile's lifetime count, for example to correct a wrong count.

        Returns the previous and new count, or None when the profile is unknown.
        """
        if profile not in self.profiles and profile not in self.counts_total:
            return None
        previous = self.counts_total.get(profile, 0)
        self.counts_total[profile] = count
        self._save()
        self._notify()
        return {"profile": profile, "previous": previous, "count": count}

    def export_profile(self, profile: str) -> dict | None:
        """The profile as portable data, or None when it does not exist."""
        p = self.profiles.get(profile)
        return export_profile(p) if p else None

    def import_profile(self, data: object, name: str | None = None, replace: bool = False) -> dict:
        """Add an exported profile. An existing profile gets the examples added, or replaced.

        Raises ValueError when the data is not a valid exported profile.
        """
        incoming = import_profile_data(data, name)
        p = self.profiles.get(incoming.name)
        created = p is None
        if created:
            self.profiles[incoming.name] = incoming
            for cb in list(self._profile_listeners):
                cb(incoming.name)
        else:
            p.drink = incoming.drink
            p.min_power_w = incoming.min_power_w if incoming.min_power_w is not None else p.min_power_w
            p.settle_s = incoming.settle_s if incoming.settle_s is not None else p.settle_s
            p.examples = incoming.examples if replace else [*p.examples, *incoming.examples]
        self._retune()
        self._save()
        self._notify()
        return {
            "profile": incoming.name,
            "created": created,
            "examples": len(self.profiles[incoming.name].examples),
        }

    def delete_profile(self, profile: str, keep_counter: bool = False) -> bool:
        """Forget a profile. Unless keep_counter, its count and counter entity go too."""
        if profile not in self.profiles and profile not in self.counts_total:
            return False
        self.profiles.pop(profile, None)
        if not keep_counter:
            self.counts_total.pop(profile, None)
            for cb in list(self._profile_removed_listeners):
                cb(profile)
        self._retune()
        self._save()
        self._notify()
        return True

    def set_detecting(self, on: bool) -> None:
        """Pause or resume detection. A wave in progress and a detect_profile run are dropped on pause."""
        self.detecting = on
        if not on:
            if self.learning:
                self._finish_learning("cancelled")
            self.detector = self._new_detector()
        self._notify()

    # ---- storage ---------------------------------------------------------

    def _data(self) -> dict:
        return {
            "profiles": {n: asdict(p) for n, p in self.profiles.items()},
            "waves": self.waves,
            "counts_total": self.counts_total,
            "idle_max_w": self.idle_max_w,
        }

    def _save(self) -> None:
        self._store.async_delay_save(self._data, 10)


__all__ = ["CoffeeEngine", "read_plug"]

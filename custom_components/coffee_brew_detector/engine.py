"""Runtime engine: reads power, detects waves, matches profiles, keeps counters."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
import logging
import math
import time

import aiohttp
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.history import state_changes_during_period
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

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
    EXPORT_FORMAT,
    SINCE_PREV_CAP_S,
    START_W,
    SURE_STREAK,
    Live,
    Profile,
    Wave,
    WaveDetector,
    classify,
    drink_counters,
    early_verdict,
    export_profile,
    import_profile_data,
    is_drink,
    profile_from_stored,
    quiet_seconds,
    snapshot_profiles,
    start_threshold,
)
from .history import MAX_RANGE_S, bare_waves, describe, example_of, idle_level, waves_from_readings
from .maintenance import Task, load_tasks
from .phases import PhaseModel, build_model

_LOGGER = logging.getLogger(__name__)

DRINK_EVENT = f"{DOMAIN}_drink"
RECORD_PROFILE_EVENT = f"{DOMAIN}_record_profile"

EARLY_CHECK_S = 2.0  # check the wave in progress at most this often (the check runs in the executor)
BREWING_IDLE_OFF_S = 5.0  # Brewing turns off after this long idle (dips inside a cup are 2-4 s)
IDLE_CONFIRM_S = 5.0  # record_profile: idle must hold this long before waiting for the wave
DEFAULT_TIMEOUT_S = 60.0  # record_profile: give up when no wave starts within this time
HOLD_AFTER_S = 2.0  # a power sensor that reports only changes: repeat its last reading after this long without one
HOLD_MAX_S = 600.0  # ...but not for longer than this; a sensor silent that long is treated as gone

PHASE_WAITING_FOR_IDLE = "waiting_for_idle"
PHASE_WAITING_FOR_WAVE = "waiting_for_wave"
PHASE_RECORDING = "recording"


PLUG_ERRORS = (aiohttp.ClientError, KeyError, TypeError, ValueError, TimeoutError)  # what read_plug can raise


def _watts(value: object) -> float:
    """A plug's reading as a number; ValueError for null, NaN or Infinity."""
    watts = float(value)  # TypeError for null, ValueError for text
    if not math.isfinite(watts):
        raise ValueError(f"The plug reported {value}")
    return watts


async def read_plug(session: aiohttp.ClientSession, host: str) -> float:
    """Read watts straight from a Shelly plug (gen 1 or gen 2+)."""
    timeout = aiohttp.ClientTimeout(total=2)
    try:
        async with session.get(f"http://{host}/meter/0", timeout=timeout) as resp:
            if resp.status == 200:
                return _watts((await resp.json(content_type=None))["power"])
    except PLUG_ERRORS:
        pass
    async with session.get(f"http://{host}/rpc/Switch.GetStatus?id=0", timeout=timeout) as resp:
        resp.raise_for_status()
        return _watts((await resp.json(content_type=None))["apower"])


@dataclass
class Learning:
    """A record_profile run in progress."""

    profile: str
    brewing: bool
    timeout_s: float = DEFAULT_TIMEOUT_S
    settle_s: float | None = None  # None = the detector's learned quiet time
    min_power_w: float | None = None  # None = no minimum while learning
    counters: dict[str, int] | None = None  # None = keep the profile's counters (its own for a new profile)
    phase: str = PHASE_WAITING_FOR_IDLE
    idle_since: float | None = None
    idle_max_w: float = 0.0
    deadline: float | None = None  # when to give up waiting for the wave
    idle_deadline: float | None = None  # when to give up waiting for the machine to be idle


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
        self.current_profile: str | None = None  # last recognised profile, shown by the Recent profile sensor
        self._early: tuple[str | None, int] = (None, 0)  # candidate for the wave in progress, streak
        self._before_wave: str | None = None  # current_profile when the wave in progress started
        self._named_early = False  # the Recent profile was set by an early guess during this wave
        self.brewing = False  # a drink is on its way (the wave in progress can only be a drink)
        self._brewing_streak = 0
        self._idle_since: float | None = None  # when the power last dropped below the start threshold
        self.learning: Learning | None = None
        self._last_watts: float | None = None  # the latest reading; the tick feeds it to learning
        self._last_reading_ts: float | None = None  # when a sensor or plug last gave one (not a held repeat)
        self._last_idle_log: float | None = None
        self.source = "entity"
        self._listeners: list[Callable[[], None]] = []
        self._profile_listeners: list[Callable[[str], None]] = []
        self._profile_removed_listeners: list[Callable[[str], None]] = []
        self._poll_failures = 0
        self._busy = False
        self.detecting = True
        self.tasks: dict[str, Task] = load_tasks(None)
        self._overdue: dict[str, bool] = {}
        # Matching runs in the executor, off the event loop. Finished waves wait here and are
        # handled one at a time, in order; an early check is skipped while the last one still runs.
        self._pending: deque[Wave] = deque()
        self._handling = False
        self._early_busy = False
        self._early_at: float | None = None  # when the last early check started
        self.phase_model: PhaseModel | None = None  # times per level of each profile, see phases.py
        self._model_busy = False
        self._model_again = False
        self.live: Live | None = None  # what the wave in progress can still be, by its times per level
        self._wave_number = 0  # goes up when a wave starts, so a late early check for an old wave is dropped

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
        self.profiles = {name: profile_from_stored(name, p) for name, p in stored.get("profiles", {}).items()}
        for p in self.profiles.values():  # examples saved before the cap was lowered
            for ex in p.examples:
                ex["since_prev_s"] = min(ex.get("since_prev_s", SINCE_PREV_CAP_S), SINCE_PREV_CAP_S)
        self.waves = stored.get("waves", [])
        self.counts_total = stored.get("counts_total", {})
        self.idle_max_w = stored.get("idle_max_w")
        self.current_profile = stored.get("current_profile")
        self.detecting = stored.get("detecting", True)
        self.tasks = load_tasks(stored.get("maintenance"))
        self._overdue = self._overdue_now()
        if self.waves:
            self.last_wave = Wave(**self.waves[-1])
        self.detector = self._new_detector()

        self._schedule_phase_model()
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
        except PLUG_ERRORS as err:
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
            self._last_watts = None  # the sensor is gone: nothing to hold
            return
        try:
            watts = float(state.state)
        except ValueError:
            self._last_watts = None  # unavailable or unknown: nothing to hold
            return
        self.sample(state.last_updated.timestamp(), watts)

    @callback
    def _async_tick(self, _now: datetime) -> None:
        if not self.detecting:
            return
        now = time.time()
        self._check_timeout(now)
        if self.learning and self.learning.phase == PHASE_WAITING_FOR_IDLE and self._last_watts is not None:
            # A sensor that reports only changes sends nothing while the machine is idle: idle holds by the clock.
            self._learning_sample(now, self._last_watts)
        if self._must_hold_reading(now):
            # A sensor that reports only changes repeats nothing during a plateau: the power is still what it was.
            self.sample(now, self._last_watts, held=True)
        if self._overdue_now() != self._overdue:  # a due day came
            self._overdue = self._overdue_now()
            self._notify()
        wave = self.detector.flush(now)
        if wave:
            self._wave_done(wave)
        else:
            self._recognise_early(now)

    def _must_hold_reading(self, now: float) -> bool:
        if self.source != "entity" or not self.detector.active:
            return False
        if self._last_watts is None or self._last_reading_ts is None:
            return False
        return HOLD_AFTER_S <= now - self._last_reading_ts <= HOLD_MAX_S

    @callback
    def sample(self, ts: float, watts: float, *, held: bool = False) -> None:
        if not self.detecting:
            if self.learning:
                _LOGGER.debug("Sample %.1f W ignored: detection is off, so learning cannot progress", watts)
            return
        self._last_watts = watts
        if not held:
            self._last_reading_ts = ts
        was_active = self.detector.active
        for wave in (self.detector.flush(ts), self.detector.feed(ts, watts)):
            if wave:
                self._wave_done(wave)
        if self.learning:
            self._learning_sample(ts, watts)
        self._idle_since = (self._idle_since or ts) if watts < self.detector.start_w else None
        if self.brewing and self._idle_since is not None and ts - self._idle_since >= BREWING_IDLE_OFF_S:
            self.brewing, self._brewing_streak = False, 0  # the drink is done; no need to wait for the wave end
            self._notify()
        if self.detector.active and not was_active:
            self._before_wave, self._early = self.current_profile, (None, 0)
            self._wave_number += 1
            self.live = None
            self._early_at = None  # check a new wave on the next tick
        if self.detector.active != was_active:
            self._notify()

    # ---- early recognition -----------------------------------------------

    def _recognise_early(self, now: float | None = None) -> None:
        """Name the wave in progress as soon as only one profile still fits it.

        The check runs in the executor, at most every EARLY_CHECK_S, and never twice at once.
        """
        if not self.detector.active or self.learning or self._early_busy:
            return
        if now is not None and self._early_at is not None and now - self._early_at < EARLY_CHECK_S:
            return
        self._early_at = now
        self._early_busy = True
        self.entry.async_create_background_task(
            self.hass,
            self._async_recognise_early(
                self._wave_number,
                self.detector.curve_so_far(),
                snapshot_profiles(self.profiles),
                self.detector.start_w,
                self.phase_model,
            ),
            f"{DOMAIN} early recognition",
        )

    async def _async_recognise_early(
        self,
        wave_number: int,
        curve: list[list[float]],
        profiles: dict[str, Profile],
        start_w: float,
        model: PhaseModel | None = None,
    ) -> None:
        try:
            name, drink, live = await self.hass.async_add_executor_job(early_verdict, curve, profiles, start_w, model)
        finally:
            self._early_busy = False
        if wave_number != self._wave_number or not self.detector.active or self.learning:
            return  # the wave ended, or learning started, while the check ran
        self._apply_early(name, drink, live)

    def _apply_early(self, name: str | None, drink: bool | None, live: Live | None = None) -> None:
        previous, streak = self._early
        streak = streak + 1 if name and name == previous else (1 if name else 0)
        self._early = (name, streak)
        if live != self.live:
            self.live = live
            self._notify()
        if name and streak >= SURE_STREAK and self.current_profile != name:
            self.current_profile, self._named_early = name, True
            self._notify()
        # times per level only ever rule profiles out, so one check is enough; the curve needs a streak
        self._update_brewing(drink, needed=1 if live is not None else SURE_STREAK)

    def _update_brewing(self, verdict: bool | None, needed: int = SURE_STREAK) -> None:
        """Brewing turns on after `needed` checks that only drinks fit, off when a non-drink fits.

        It does not turn on while the machine is idle; sample() turns it off after BREWING_IDLE_OFF_S idle.
        """
        idle = self._idle_since is not None
        if verdict is True and not idle:
            self._brewing_streak += 1
        elif verdict is False:
            self._brewing_streak = 0
        ready = self._brewing_streak >= needed and not idle
        brewing = False if verdict is False else (self.brewing or ready)
        if brewing != self.brewing:
            self.brewing = brewing
            self._notify()

    # ---- record_profile --------------------------------------------------

    def record_profile(
        self,
        profile: str,
        brewing: bool,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        settle_s: float | None = None,
        min_power_w: float | None = None,
        counters: dict[str, int] | None = None,
    ) -> None:
        """Learn a profile: wait for idle, record the next wave, stop by itself.

        timeout_s: how long to wait for the machine to be idle, and again for the action once it is.
        settle_s: how long the machine must be idle after the wave before it is saved.
        min_power_w: waves that peak lower are not learned, and later not counted as this profile.
        counters: what one wave adds, per counter (for example a double espresso:
        {"Espresso": 2}); None keeps an existing profile's counters, or {profile: 1}.
        """
        _LOGGER.debug(
            "Learning '%s' started (brewing=%s, timeout %ss, detecting=%s, start threshold %.1f W)",
            profile,
            brewing,
            timeout_s,
            self.detecting,
            self.detector.start_w,
        )
        self._last_idle_log = None
        self._seed_last_watts()
        self.learning = Learning(
            profile=profile,
            brewing=brewing,
            timeout_s=timeout_s,
            settle_s=settle_s,
            min_power_w=min_power_w,
            counters=counters,
            idle_deadline=time.time() + timeout_s,
        )
        self._retune()
        self._notify()

    def _seed_last_watts(self) -> None:
        """Start from the power entity's current state: a sensor that reports only changes may not report again."""
        state = self.hass.states.get(self.power_entity)
        if state is None or not isinstance(state.state, str):
            return
        try:
            watts = float(state.state)
        except ValueError:
            return
        if math.isfinite(watts):
            self._last_watts = watts

    def cancel_record_profile(self) -> bool:
        if self.learning is None:
            return False
        self._finish_learning("cancelled")
        return True

    def _learning_sample(self, ts: float, watts: float) -> None:
        learn = self.learning
        if learn.phase == PHASE_WAITING_FOR_IDLE:
            if self.detector.active or watts >= max(START_W, self.detector.start_w):
                if learn.idle_since is not None or self._last_idle_log is None:
                    _LOGGER.debug(
                        "Learning '%s': waiting for idle, %.1f W is not idle (needs < %.1f W for %ss)",
                        learn.profile,
                        watts,
                        max(START_W, self.detector.start_w),
                        IDLE_CONFIRM_S,
                    )
                    self._last_idle_log = ts
                learn.idle_since, learn.idle_max_w = None, 0.0
                return
            learn.idle_since = learn.idle_since or ts
            learn.idle_max_w = max(learn.idle_max_w, watts)
            if ts - learn.idle_since >= IDLE_CONFIRM_S:
                self.idle_max_w = learn.idle_max_w
                self._retune()
                _LOGGER.debug(
                    "Learning '%s': idle confirmed at %.1f W, waiting up to %ss for the wave",
                    learn.profile,
                    learn.idle_max_w,
                    learn.timeout_s,
                )
                learn.phase, learn.deadline = PHASE_WAITING_FOR_WAVE, ts + learn.timeout_s
                self._notify()
        elif learn.phase == PHASE_WAITING_FOR_WAVE and self.detector.active:
            _LOGGER.debug("Learning '%s': wave started at %.1f W, recording", learn.profile, watts)
            learn.phase = PHASE_RECORDING
            self._notify()

    def _check_timeout(self, now: float) -> None:
        learn = self.learning
        if not learn:
            return
        waiting_for_wave = learn.phase == PHASE_WAITING_FOR_WAVE and learn.deadline and now >= learn.deadline
        waiting_for_idle = learn.phase == PHASE_WAITING_FOR_IDLE and learn.idle_deadline and now >= learn.idle_deadline
        if waiting_for_wave or waiting_for_idle:
            self._finish_learning("timeout")

    def _learn(self, wave: Wave) -> None:
        learn = self.learning
        p = self.profiles.get(learn.profile)
        new = p is None
        if new:
            p = Profile(name=learn.profile, brewing=learn.brewing)
            self.profiles[learn.profile] = p
        p.brewing = learn.brewing
        if learn.min_power_w is not None:
            p.min_power_w = learn.min_power_w
        if learn.settle_s is not None:
            p.settle_s = learn.settle_s
        if learn.counters is not None:
            p.counters = {} if learn.counters == {p.name: 1} else dict(learn.counters)
        p.examples.append({**wave.features, "curve": [list(point) for point in wave.curve]})
        wave.profile, wave.source, wave.distance = learn.profile, "learned", 0.0
        self._announce_counters(p)
        self._count(wave, learn.profile)
        self._finish_learning("saved", wave)

    def _finish_learning(self, result: str, wave: Wave | None = None) -> None:
        learn, self.learning = self.learning, None
        _LOGGER.debug("Learning '%s' finished: %s (phase was %s)", learn.profile, result, learn.phase)
        data = {"entry_id": self.entry.entry_id, "profile": learn.profile, "result": result}
        if wave is not None:
            data |= {"examples": len(self.profiles[learn.profile].examples), "features": dict(wave.features)}
        self.hass.bus.async_fire(RECORD_PROFILE_EVENT, data)
        self._retune()
        self._save()
        self._notify()

    # ---- waves -----------------------------------------------------------

    def _wave_done(self, wave: Wave) -> None:
        """Queue a finished wave; one background task handles the queue in order."""
        self._pending.append(wave)
        if not self._handling:
            self._handling = True
            self.entry.async_create_background_task(self.hass, self._async_handle_pending(), f"{DOMAIN} waves")

    async def _async_handle_pending(self) -> None:
        try:
            while self._pending:
                await self._async_handle(self._pending.popleft())
        finally:
            self._handling = False

    async def _async_handle(self, wave: Wave) -> None:
        learn = self.learning
        too_small = learn and learn.min_power_w is not None and wave.features["peak_w"] < learn.min_power_w
        if learn and learn.phase == PHASE_RECORDING and too_small:
            learn.phase = PHASE_WAITING_FOR_WAVE  # not the action; keep waiting until the timeout
        recording = bool(learn and learn.phase == PHASE_RECORDING)
        parts = await self.hass.async_add_executor_job(
            classify, wave, snapshot_profiles(self.profiles), self.detector.start_w, not recording, self.phase_model
        )
        if recording and self.learning is not learn:
            recording = False  # learning was cancelled while the wave was matched
        if recording:
            self._learn(wave)
        elif wave.profile:
            self._count(wave, wave.profile)
        for part in parts or []:  # two actions close together, counted one by one
            self._count(part, part.profile)
            self._log(part)
        final = parts[-1] if parts else wave
        if final.profile:
            self.current_profile = final.profile  # the final match wins over an early guess
        elif self._named_early:
            self.current_profile = self._before_wave  # the early guess did not hold
        self._early, self._named_early = (None, 0), False
        self.brewing, self._brewing_streak = False, 0  # the drink (if any) is done
        self.live = None
        self.last_wave = final
        if not parts:
            self._log(wave)
        self._save()
        self._notify()

    def _bump_counters(self, name: str) -> dict[str, int]:
        """Add one run of profile `name` to each of its counters. Returns what was added per counter."""
        p = self.profiles.get(name)
        amounts = p.amounts if p else {name: 1}
        for counter, amount in amounts.items():
            new_counter = counter not in self.counts_total
            self.counts_total[counter] = self.counts_total.get(counter, 0) + amount
            if new_counter:
                for cb in list(self._profile_listeners):
                    cb(counter)
        return amounts

    def _count(self, wave: Wave, name: str) -> None:
        """Add a wave of profile `name` to each of its counters."""
        amounts = self._bump_counters(name)
        wave.counted = ", ".join(amounts)
        if is_drink(wave, self.profiles):
            drinks = drink_counters(self.profiles)
            drink = {c: a for c, a in amounts.items() if c in drinks} or amounts
            first = next(iter(drink))
            self.hass.bus.async_fire(
                DRINK_EVENT,
                {
                    "entry_id": self.entry.entry_id,
                    "profile": name,
                    "counters": {c: {"added": a, "count": self.counts_total[c]} for c, a in amounts.items()},
                    "added": sum(drink.values()),  # drinks: only the drink counters (see drink_counters)
                    "counter": first,
                    "count": self.counts_total[first],
                    "energy_wh": wave.features["energy_wh"],
                    "duration_s": wave.features["duration_s"],
                },
            )

    def _announce_counters(self, p: Profile) -> None:
        """Make sure a counter sensor exists for each of the profile's counters."""
        for counter in p.amounts:
            for cb in list(self._profile_listeners):
                cb(counter)

    def counter_names(self) -> set[str]:
        """Every counter a profile adds to, plus counters kept after deleting a profile."""
        return {c for p in self.profiles.values() for c in p.amounts} | set(self.counts_total)

    def _log(self, wave: Wave) -> None:
        self.waves = [w for w in self.waves if w["id"] != wave.id]
        self.waves.append(wave.as_dict())
        del self.waves[:-WAVE_LOG_SIZE]

    # ---- profiles ------------------------------------------------------

    def set_count(self, profile: str, count: int) -> dict | None:
        """Set a counter's lifetime count, for example to correct a wrong count.

        Returns the previous and new count, or None when there is no such counter.
        """
        if profile not in self.counter_names():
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

    def import_profile(
        self,
        data: object,
        name: str | None = None,
        replace: bool = False,
        *,
        brewing: bool | None = None,
        counters: dict[str, int] | None = None,
        min_power_w: float | None = None,
        settle_s: float | None = None,
    ) -> dict:
        """Add an exported profile, or bare waves. An existing profile gets the examples added, or replaced.

        Bare waves ({"curve": ...}, {"curves": ...} or {"watts": ...}) need a name, and
        a new profile also needs brewing. Fields given here win over the exported data;
        an existing profile keeps what it has for fields left out.
        Raises ValueError when the data is not valid.
        """
        if isinstance(data, dict) and data.get("format") == EXPORT_FORMAT:
            incoming = import_profile_data(data, name)
            if brewing is not None:
                incoming.brewing = brewing
            if counters is not None:
                incoming.counters = {} if counters == {incoming.name: 1} else dict(counters)
            if min_power_w is not None:
                incoming.min_power_w = min_power_w
            if settle_s is not None:
                incoming.settle_s = settle_s
        elif isinstance(data, dict) and any(key in data for key in ("curve", "curves", "watts")):
            waves = bare_waves(data, self.detector.start_w, self._quiet_s(settle_s))
            incoming = self._with_waves(name, waves, brewing, counters, min_power_w, settle_s, floor=min_power_w)
        else:
            raise ValueError(
                f"Not an exported profile (format must be {EXPORT_FORMAT}) and not a wave (curve, curves or watts)"
            )
        return self._merge_profile(incoming, replace)

    def _quiet_s(self, settle_s: float | None) -> float:
        return max(quiet_seconds(self.profiles), settle_s or 0.0)

    def _with_waves(
        self,
        name: str | None,
        waves: list[Wave],
        brewing: bool | None,
        counters: dict[str, int] | None,
        min_power_w: float | None,
        settle_s: float | None,
        floor: float | None = None,
    ) -> Profile:
        """A profile made of waves, with its settings from the arguments or, for an existing profile, from itself."""
        name = (name or "").strip()
        if not name:
            raise ValueError("Give a profile name for these waves")
        floor = floor if floor is not None else getattr(self.profiles.get(name), "min_power_w", None)
        if floor is not None and any(w.features["peak_w"] < floor for w in waves):
            raise ValueError(f"A wave peaks below the minimum power of {floor:g} W")
        have = self.profiles.get(name)
        if brewing is None and have is None:
            raise ValueError("A new profile needs brewing: say whether the action makes a drink")
        if counters is None:
            counters = dict(have.counters) if have else {}
        elif counters == {name: 1}:
            counters = {}
        return Profile(
            name=name,
            brewing=have.brewing if brewing is None else brewing,
            examples=[example_of(w) for w in waves],
            min_power_w=min_power_w,
            settle_s=settle_s,
            counters=counters,
        )

    def _merge_profile(self, incoming: Profile, replace: bool) -> dict:
        p = self.profiles.get(incoming.name)
        created = p is None
        if created:
            self.profiles[incoming.name] = incoming
            self._announce_counters(incoming)
        else:
            p.brewing = incoming.brewing
            p.min_power_w = incoming.min_power_w if incoming.min_power_w is not None else p.min_power_w
            p.settle_s = incoming.settle_s if incoming.settle_s is not None else p.settle_s
            p.counters = incoming.counters
            p.examples = incoming.examples if replace else [*p.examples, *incoming.examples]
            self._announce_counters(p)
        self._retune()
        self._save()
        self._notify()
        return {
            "profile": incoming.name,
            "created": created,
            "examples": len(self.profiles[incoming.name].examples),
        }

    async def async_import_from_history(
        self,
        name: str,
        start: datetime,
        end: datetime,
        *,
        entity_id: str | None = None,
        brewing: bool | None = None,
        counters: dict[str, int] | None = None,
        min_power_w: float | None = None,
        settle_s: float | None = None,
        wave_number: int | None = None,
        add_counts: bool = False,
        replace: bool = False,
        preview: bool = True,
    ) -> dict:
        """Take a wave from the recorder's history of the power sensor and add it as an example.

        With preview nothing changes: the waves found in the range are described, with how
        near each profile is. Raises ValueError when no wave, or not exactly one, is chosen.
        """
        if not start < end:
            raise ValueError("The end must be after the start")
        if (end - start).total_seconds() > MAX_RANGE_S:
            raise ValueError(f"The range is longer than {MAX_RANGE_S / 3600:g} hours; narrow it down to the wave")
        entity = entity_id or self.power_entity
        readings = await self._async_readings(entity, start, end)
        if len(readings) < 2:
            raise ValueError(f"No readings of {entity} between {start} and {end}: is it in the recorder history?")
        have = self.profiles.get(name)
        floor = min_power_w if min_power_w is not None else getattr(have, "min_power_w", None)
        idle_w = await self.hass.async_add_executor_job(idle_level, readings)
        start_w = start_threshold(idle_w) if idle_w is not None else self.detector.start_w
        waves = await self.hass.async_add_executor_job(waves_from_readings, readings, start_w, self._quiet_s(settle_s))
        found = [w for w in waves if floor is None or w.features["peak_w"] >= floor]
        profiles, model = dict(self.profiles), self.phase_model
        described = []
        for number, wave in enumerate(found, start=1):
            info = await self.hass.async_add_executor_job(describe, wave, profiles, start_w, model)
            started = dt_util.as_local(dt_util.utc_from_timestamp(wave.started)).isoformat()
            described.append({"wave_number": number, "started": started, **info})
        result: dict = {
            "entity_id": entity,
            "readings": len(readings),
            "start_level_w": start_w,
            "idle_level_w": idle_w,  # the noise before and after the wave in the range; None: the usual level was used
            "found_waves": len(found),
            "waves": described,
        }
        chosen = self._choose_wave(found, wave_number, preview)
        if chosen is not None:
            info = described[found.index(chosen)]
            warnings = []
            if info["detector_would_pick"] != name:
                warnings.append(f"The detector would pick {info['detector_would_pick']}, not {name}: check the range.")
            if len(readings) < 0.5 * info["duration_s"]:
                warnings.append("The history has few readings for this wave: the curve is coarser than a live one.")
            result["warnings"] = warnings
        if preview or chosen is None:
            return result | {"added": False}
        incoming = self._with_waves(name, [chosen], brewing, counters, min_power_w, settle_s)
        merged = self._merge_profile(incoming, replace)
        added = self._bump_counters(name) if add_counts else {}
        if added:
            self._save()
            self._notify()
        return result | {"added": True, **merged, "counted": added}

    @staticmethod
    def _choose_wave(found: list[Wave], wave_number: int | None, preview: bool) -> Wave | None:
        if wave_number is not None:
            if not 1 <= wave_number <= len(found):
                raise ValueError(f"wave_number {wave_number}: the range holds {len(found)} wave(s)")
            return found[wave_number - 1]
        if len(found) == 1:
            return found[0]
        if preview:
            return None
        if not found:
            raise ValueError("No wave in this range: it never rose above the start level (try a wider range)")
        raise ValueError(f"The range holds {len(found)} waves: give wave_number (see preview) or narrow the range")

    async def _async_readings(self, entity_id: str, start: datetime, end: datetime) -> list[tuple[float, float]]:
        """(unix seconds, watts) of the entity's recorded states, from the state at `start` on."""
        states = await get_instance(self.hass).async_add_executor_job(
            state_changes_during_period, self.hass, start, end, entity_id, True, False, None, True
        )
        out = []
        for state in states.get(entity_id, []):
            try:
                out.append((state.last_updated_timestamp, float(state.state)))
            except (TypeError, ValueError):
                continue  # unavailable, unknown
        return out

    def update_profile(
        self,
        profile: str,
        brewing: bool | None = None,
        counters: dict[str, int] | None = None,
        min_power_w: float | None = None,
        settle_s: float | None = None,
    ) -> dict | None:
        """Change a profile's settings without recording it again. None when there is no such profile.

        Counters it no longer adds to keep their count (delete_profile or set_count tidy them up).
        """
        p = self.profiles.get(profile)
        if p is None:
            return None
        if brewing is not None:
            p.brewing = brewing
        if counters is not None:
            p.counters = {} if counters == {p.name: 1} else dict(counters)
        if min_power_w is not None:
            p.min_power_w = min_power_w
        if settle_s is not None:
            p.settle_s = settle_s
        self._announce_counters(p)
        self._retune()
        self._save()
        self._notify()
        return {"profile": p.name, "brewing": p.brewing, "counters": p.amounts}

    def delete_profile(self, profile: str, keep_counter: bool = False) -> bool:
        """Forget a profile. Unless keep_counter, its counters go too, when no other profile uses them."""
        if profile not in self.profiles and profile not in self.counts_total:
            return False
        p = self.profiles.pop(profile, None)
        for counter in p.amounts if p else [profile]:
            in_use = any(counter in other.amounts for other in self.profiles.values())
            if not keep_counter and not in_use:
                self.counts_total.pop(counter, None)
                for cb in list(self._profile_removed_listeners):
                    cb(counter)
        if self.current_profile == profile:
            self.current_profile = None
        self._retune()
        self._save()
        self._notify()
        return True

    # ---- maintenance (water filter, descaling) -----------------------------

    def _overdue_now(self) -> dict[str, bool]:
        today = dt_util.now().date()
        return {name: t.overdue(today) for name, t in self.tasks.items()}

    def mark_done(self, task: str, day: date | None = None) -> dict:
        """A maintenance task was done (today, or on `day`)."""
        t = self.tasks[task]
        t.last_done = dt_util.now().date() if day is None else day
        self._overdue = self._overdue_now()
        self._save()
        self._notify()
        return {"task": task, "last_done": t.last_done.isoformat(), "due": t.due.isoformat()}

    def set_interval(self, task: str, days: int) -> None:
        """How many days until a maintenance task is due again."""
        self.tasks[task].interval_days = days
        self._overdue = self._overdue_now()
        self._save()
        self._notify()

    def set_detecting(self, on: bool) -> None:
        """Pause or resume detection. A wave in progress and a record_profile run are dropped on pause."""
        self.detecting = on
        if not on:
            if self.learning:
                self._finish_learning("cancelled")
            self.detector = self._new_detector()
        self._save()  # a pause lasts through a restart or a reload
        self._notify()

    # ---- storage ---------------------------------------------------------

    def _data(self) -> dict:
        return {
            "profiles": {n: asdict(p) for n, p in self.profiles.items()},
            "waves": self.waves,
            "counts_total": self.counts_total,
            "idle_max_w": self.idle_max_w,
            "current_profile": self.current_profile,
            "detecting": self.detecting,
            "maintenance": {name: t.as_dict() for name, t in self.tasks.items()},
        }

    def _save(self) -> None:
        self._store.async_delay_save(self._data, 10)
        self._schedule_phase_model()  # profiles or the wave log changed

    # ---- phase model -----------------------------------------------------

    def _schedule_phase_model(self) -> None:
        """Rebuild the times per level in the executor; once at a time, again if asked meanwhile."""
        if self._model_busy:
            self._model_again = True
            return
        self._model_busy = True
        self.entry.async_create_background_task(self.hass, self._async_build_phase_model(), f"{DOMAIN} phases")

    async def _async_build_phase_model(self) -> None:
        try:
            while True:
                self._model_again = False
                examples = {
                    name: [ex["curve"] for ex in p.examples if ex.get("curve")] for name, p in self.profiles.items()
                }
                counted = [
                    (w.get("profile"), w.get("distance"), w.get("curve")) for w in self.waves if w.get("profile")
                ]
                self.phase_model = await self.hass.async_add_executor_job(
                    build_model, examples, counted, self.detector.start_w
                )
                if not self._model_again:
                    break
        finally:
            self._model_busy = False
        self._notify()


__all__ = ["CoffeeEngine", "read_plug"]

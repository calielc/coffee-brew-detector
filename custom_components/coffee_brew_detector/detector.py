"""Wave detection and profile matching. Pure Python, no Home Assistant imports."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
import uuid

START_W = 5.0  # a wave starts when power reaches this (standby is about 2 W)
QUIET_S = 20.0  # a wave ends after this long below START_W
HEATER_W = 1000.0  # brew heater plateau is about 1100-1300 W
POWERUP_W = 1600.0  # power-up burst peaks at about 1750-1900 W
MAX_DISTANCE = 2.5  # farther than this from every example = "unknown"

# Feature scales for the distance: one "unit" of difference per feature.
SCALES = {
    "peak_w": 300.0,
    "energy_wh": 2.0,
    "duration_s": 15.0,
    "above_heater_s": 6.0,
    "above_powerup_s": 3.0,
    "since_prev_s": 120.0,
    "start_w": 300.0,
}
SINCE_PREV_CAP_S = 600.0


@dataclass
class Wave:
    """One finished wave and what it was matched to."""

    id: str
    started: float  # unix seconds
    ended: float
    curve: list[list[float]]  # [[seconds since start, watts], ...]
    features: dict[str, float]
    profile: str | None = None
    distance: float | None = None
    source: str = "auto"  # auto, rule, label
    counted: str | None = None  # profile this wave was counted under, if any

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Profile:
    """A named kind of wave, learned from labelled examples."""

    name: str
    drink: bool
    examples: list[dict[str, float]] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


def wave_features(samples: list[tuple[float, float]], since_prev_s: float) -> dict[str, float]:
    """Compute matching features from (unix_ts, watts) samples of one wave."""
    peak = max(w for _, w in samples)
    energy = 0.0
    above_heater = 0.0
    above_powerup = 0.0
    for (t0, w0), (t1, _) in zip(samples, samples[1:]):
        dt = t1 - t0
        energy += w0 * dt / 3600.0
        if w0 >= HEATER_W:
            above_heater += dt
        if w0 >= POWERUP_W:
            above_powerup += dt
    return {
        "peak_w": round(peak, 1),
        "energy_wh": round(energy, 2),
        "duration_s": round(samples[-1][0] - samples[0][0], 1),
        "above_heater_s": round(above_heater, 1),
        "above_powerup_s": round(above_powerup, 1),
        "since_prev_s": round(min(since_prev_s, SINCE_PREV_CAP_S), 1),
        "start_w": round(samples[0][1], 1),
    }


def distance(a: dict[str, float], b: dict[str, float]) -> float:
    """Scaled Euclidean distance between two feature sets."""
    return math.sqrt(sum(((a[k] - b[k]) / s) ** 2 for k, s in SCALES.items()))


class WaveDetector:
    """Feed power samples; returns a finished Wave when one ends."""

    def __init__(self) -> None:
        self._samples: list[tuple[float, float]] = []
        self._last_active: float | None = None
        self._last_wave_end: float | None = None

    @property
    def active(self) -> bool:
        return bool(self._samples)

    def feed(self, ts: float, watts: float) -> Wave | None:
        """Add one sample. Returns the finished wave, if this sample closed one."""
        finished = None
        if self._samples and self._last_active is not None and ts - self._last_active >= QUIET_S:
            finished = self._close()
        if watts >= START_W:
            if not self._samples:
                self._samples = []
            self._samples.append((ts, watts))
            self._last_active = ts
        elif self._samples:
            self._samples.append((ts, watts))
        return finished

    def flush(self, now: float) -> Wave | None:
        """Close the wave if it has been quiet long enough (call on a timer)."""
        if self._samples and self._last_active is not None and now - self._last_active >= QUIET_S:
            return self._close()
        return None

    def close_now(self) -> Wave | None:
        """Close the wave in progress right away (end of a recording)."""
        return self._close() if self._samples else None

    def _close(self) -> Wave | None:
        last = max(i for i, (_, w) in enumerate(self._samples) if w >= START_W)
        samples = self._samples[: last + 1]
        self._samples = []
        self._last_active = None
        start = samples[0][0]
        since_prev = start - self._last_wave_end if self._last_wave_end else SINCE_PREV_CAP_S
        self._last_wave_end = samples[-1][0]
        if len(samples) < 2:
            samples = [samples[0], (samples[0][0] + 1.0, samples[0][1])]
        return Wave(
            id=uuid.uuid4().hex[:12],
            started=start,
            ended=samples[-1][0],
            curve=[[round(t - start, 1), round(w, 1)] for t, w in samples],
            features=wave_features(samples, since_prev),
        )


def match(wave: Wave, profiles: dict[str, Profile]) -> None:
    """Set wave.profile/distance from the nearest recorded example (None if none is close)."""
    best_name, best_d = None, math.inf
    for p in profiles.values():
        for ex in p.examples:
            d = distance(wave.features, ex)
            if d < best_d:
                best_name, best_d = p.name, d
    wave.source = "auto"
    if best_name is None:
        wave.profile, wave.distance = None, None
        return
    wave.distance = round(best_d, 2)
    wave.profile = best_name if best_d <= MAX_DISTANCE else None


def is_drink(wave: Wave, profiles: dict[str, Profile]) -> bool:
    p = profiles.get(wave.profile) if wave.profile else None
    return bool(p and p.drink)

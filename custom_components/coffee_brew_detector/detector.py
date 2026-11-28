"""Wave detection and profile matching. Pure Python, no Home Assistant imports."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from itertools import pairwise
import math
import uuid

START_W = 5.0  # lowest start threshold; the learned idle level can raise it
IDLE_MARGIN_W = 3.0  # a wave starts this far above the highest idle reading
QUIET_S = 30.0  # a wave ends after at least this long below the start threshold
VALLEY_MARGIN_S = 10.0  # extra wait beyond the longest valley seen in a profile
MIN_PEAK_FRACTION = 0.5  # a wave must reach this share of a profile's smallest peak
PEAK_HIGH = 0.5  # a peak starts above this share of the wave's highest power...
PEAK_LOW = 0.3  # ...and ends below this share (hysteresis)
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
    "peaks": 1.0,
}
SINCE_PREV_CAP_S = 300.0  # "long ago": a cold machine looks the same after 5 min or 5 h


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
    source: str = "auto"  # auto, label, learned
    counted: str | None = None  # profile this wave was counted under, if any

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Profile:
    """A named kind of wave, learned from examples."""

    name: str
    drink: bool
    examples: list[dict[str, float]] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def min_peak_w(self) -> float:
        """Smallest peak among the examples (0 without examples)."""
        return min((ex["peak_w"] for ex in self.examples), default=0.0)

    @property
    def longest_valley_s(self) -> float:
        """Longest dip to idle inside any example."""
        return max((ex.get("longest_valley_s", 0.0) for ex in self.examples), default=0.0)


def count_peaks(watts: list[float]) -> int:
    """Separate peaks: rises above PEAK_HIGH of the top power after a fall below PEAK_LOW."""
    top = max(watts, default=0.0)
    if top <= 0:
        return 0
    peaks, high = 0, False
    for w in watts:
        if not high and w >= PEAK_HIGH * top:
            peaks, high = peaks + 1, True
        elif high and w < PEAK_LOW * top:
            high = False
    return peaks


def wave_features(
    samples: list[tuple[float, float]], since_prev_s: float, start_w: float = START_W
) -> dict[str, float]:
    """Compute matching features from (unix_ts, watts) samples of one wave."""
    peak = max(w for _, w in samples)
    energy = 0.0
    above_heater = 0.0
    above_powerup = 0.0
    longest_valley = 0.0
    valley_start: float | None = None
    for (t0, w0), (t1, _) in pairwise(samples):
        dt = t1 - t0
        energy += w0 * dt / 3600.0
        if w0 >= HEATER_W:
            above_heater += dt
        if w0 >= POWERUP_W:
            above_powerup += dt
    for t, w in samples:
        if w < start_w:
            valley_start = t if valley_start is None else valley_start
        elif valley_start is not None:
            longest_valley = max(longest_valley, t - valley_start)
            valley_start = None
    return {
        "peak_w": round(peak, 1),
        "energy_wh": round(energy, 2),
        "duration_s": round(samples[-1][0] - samples[0][0], 1),
        "above_heater_s": round(above_heater, 1),
        "above_powerup_s": round(above_powerup, 1),
        "since_prev_s": round(min(since_prev_s, SINCE_PREV_CAP_S), 1),
        "start_w": round(samples[0][1], 1),
        "peaks": count_peaks([w for _, w in samples]),
        "longest_valley_s": round(longest_valley, 1),
    }


def distance(a: dict[str, float], b: dict[str, float]) -> float:
    """Scaled Euclidean distance over the features both sets have."""
    return math.sqrt(sum(((a[k] - b[k]) / s) ** 2 for k, s in SCALES.items() if k in a and k in b))


def start_threshold(idle_max_w: float | None) -> float:
    """Power at which a wave starts, given the highest idle reading seen."""
    if idle_max_w is None:
        return START_W
    return max(START_W, round(idle_max_w + IDLE_MARGIN_W, 1))


def quiet_seconds(profiles: dict[str, Profile]) -> float:
    """How long the power must stay idle before a wave ends.

    Longer than the longest valley inside any profile, so a profile with
    several peaks and valleys stays one wave.
    """
    longest = max((p.longest_valley_s for p in profiles.values()), default=0.0)
    return max(QUIET_S, longest + VALLEY_MARGIN_S)


class WaveDetector:
    """Feed power samples; returns a finished Wave when one ends."""

    def __init__(self, start_w: float = START_W, quiet_s: float = QUIET_S) -> None:
        self.start_w = start_w
        self.quiet_s = quiet_s
        self._samples: list[tuple[float, float]] = []
        self._last_active: float | None = None
        self._last_wave_end: float | None = None

    @property
    def active(self) -> bool:
        return bool(self._samples)

    def feed(self, ts: float, watts: float) -> Wave | None:
        """Add one sample. Returns the finished wave, if this sample closed one."""
        finished = None
        if self._samples and self._last_active is not None and ts - self._last_active >= self.quiet_s:
            finished = self._close()
        if watts >= self.start_w:
            self._samples.append((ts, watts))
            self._last_active = ts
        elif self._samples:
            self._samples.append((ts, watts))
        return finished

    def flush(self, now: float) -> Wave | None:
        """Close the wave if it has been quiet long enough (call on a timer)."""
        if self._samples and self._last_active is not None and now - self._last_active >= self.quiet_s:
            return self._close()
        return None

    def _close(self) -> Wave:
        last = max(i for i, (_, w) in enumerate(self._samples) if w >= self.start_w)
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
            features=wave_features(samples, since_prev, self.start_w),
        )


def match(wave: Wave, profiles: dict[str, Profile]) -> None:
    """Set wave.profile/distance from the nearest example (None if none is close).

    A profile is only a candidate when the wave reaches MIN_PEAK_FRACTION of
    that profile's smallest example peak, so small idle blips never match.
    """
    best_name, best_d = None, math.inf
    peak = wave.features["peak_w"]
    for p in profiles.values():
        if peak < MIN_PEAK_FRACTION * p.min_peak_w:
            continue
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

"""Wave detection and profile matching. Pure Python, no Home Assistant imports."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from itertools import combinations, pairwise
import math
import uuid

try:
    from .phases import PhaseModel, fits, still_possible
except ImportError:  # loaded as a plain module by the tests and tools/
    from phases import PhaseModel, fits, still_possible  # type: ignore[no-redef]

START_W = 10.0  # lowest start threshold, above idle twitches (up to ~8 W); the learned idle level can raise it
IDLE_MARGIN_W = 3.0  # a wave starts this far above the highest idle reading
QUIET_S = 30.0  # a wave ends after at least this long below the start threshold
VALLEY_MARGIN_S = 10.0  # extra wait beyond the longest valley seen in a profile
MIN_PEAK_FRACTION = 0.5  # a wave must reach this share of a profile's smallest peak
PEAK_HIGH = 0.5  # a peak starts above this share of the wave's highest power...
PEAK_LOW = 0.3  # ...and ends below this share (hysteresis)
HEATER_W = 1000.0  # brew heater plateau is about 1100-1300 W
POWERUP_W = 1600.0  # power-up burst peaks at about 1750-1900 W
MAX_DISTANCE = 2.5  # feature distance limit, for examples saved without a curve
MAX_CURVE_DISTANCE = 0.08  # curve distance limit: average gap after alignment, as a share of the peak
CURVE_STEP_S = 1.0  # curves are compared at one point per second
MAX_LENGTH_RATIO = 2.5  # curves whose lengths differ more than this never match
ACTIVE_FRACTION = 0.25  # "active" = at or above this share of the wave's peak
MAX_ACTIVE_RATIO = 1.4  # active time may differ this much (same action: up to ~1.1; a double: ~1.8)
SURE_MIN_FRACTION = 0.5  # a wave in progress is named only after half the example's active time
SURE_STREAK = 3  # ...and only after it was the single candidate this many checks in a row
IDLE_RESTART_S = 3.0  # live: a drink after an idle gap this long is looked at on its own
SPLIT_GAP_S = 10.0  # an unrecognised wave may be split at idle gaps at least this long
MAX_SPLIT_PARTS = 4  # into at most this many parts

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
    source: str = "auto"  # auto, learned
    counted: str | None = None  # profile this wave was counted under, if any
    levels: list[float] | None = None  # seconds at each power level (index 0 = idle), see phases.py
    phase_fits: list[str] | None = None  # profiles whose times per level the wave fits

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Profile:
    """A named kind of wave, learned from examples."""

    name: str
    brewing: bool  # a drink: turns the Brewing sensor on and fires the drink event
    examples: list[dict[str, float]] = field(default_factory=list)
    min_power_w: float | None = None  # set by the user; None = learned from the examples
    settle_s: float | None = None  # idle time that ends this profile's wave; None = default
    counters: dict[str, int] = field(default_factory=dict)  # counter -> amount; empty = {name: 1}

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def amounts(self) -> dict[str, int]:
        """What one wave of this profile adds, per counter."""
        return dict(self.counters) or {self.name: 1}

    @property
    def floor_w(self) -> float:
        """Lowest peak a wave needs to count as this profile."""
        if self.min_power_w is not None:
            return self.min_power_w
        return MIN_PEAK_FRACTION * self.min_peak_w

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
    settle = max((p.settle_s or 0.0 for p in profiles.values()), default=0.0)
    return max(QUIET_S, longest + VALLEY_MARGIN_S, settle)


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

    def curve_so_far(self) -> list[list[float]]:
        """The wave in progress as [[seconds since start, watts], ...], trailing idle left out."""
        active = [i for i, (_, w) in enumerate(self._samples) if w >= self.start_w]
        if not active:
            return []
        start = self._samples[0][0]
        return [[round(t - start, 1), round(w, 1)] for t, w in self._samples[: active[-1] + 1]]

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


def resample(curve: list[list[float]], step: float = CURVE_STEP_S) -> list[float]:
    """Watts at every `step` seconds of a [[seconds, watts], ...] curve (last value holds)."""
    if not curve:
        return []
    out, i, t = [], 0, 0.0
    while t <= curve[-1][0] + 1e-9:
        while i + 1 < len(curve) and curve[i + 1][0] <= t + 1e-9:
            i += 1
        out.append(curve[i][1])
        t += step
    return out


def dtw_gap(a: list[float], b: list[float], open_end: bool = False) -> float:
    """Average watts apart after aligning two curves with dynamic time warping.

    The alignment may stretch and shift either curve in time (within a band), so
    the same action with a burst a few seconds earlier or a longer brew still
    lines up. Returns inf when the lengths are too different to be the same action.

    open_end: `a` is a wave still in progress, compared with the best-fitting
    beginning of `b`.
    """
    n, m = len(a), len(b)
    if not n or not m:
        return math.inf
    if not open_end and max(n, m) / min(n, m) > MAX_LENGTH_RATIO:
        return math.inf
    if open_end and n > MAX_LENGTH_RATIO * m:
        return math.inf
    band = max(10, int(0.3 * max(n, m))) + abs(n - m)
    prev = [0.0] + [math.inf] * m
    for i in range(1, n + 1):
        row = [math.inf] * (m + 1)
        for j in range(max(1, i - band), min(m, i + band) + 1):
            row[j] = abs(a[i - 1] - b[j - 1]) + min(prev[j], row[j - 1], prev[j - 1])
        prev = row
    if open_end:
        return min(prev[j] / (n + j) for j in range(1, m + 1))
    return prev[m] / (n + m)


def curve_distance(a: list[list[float]], b: list[list[float]], open_end: bool = False) -> float:
    """dtw_gap as a share of the larger peak, so small and large waves compare alike."""
    ra, rb = resample(a), resample(b)
    peak = max(max(ra, default=0.0), max(rb, default=0.0))
    if peak <= 0:
        return math.inf
    return dtw_gap(ra, rb, open_end) / peak


def active_seconds(curve: list[list[float]]) -> float:
    """Seconds at or above ACTIVE_FRACTION of the curve's own peak."""
    peak = max((w for _, w in curve), default=0.0)
    return sum(t1 - t0 for (t0, w0), (t1, _) in pairwise(curve) if peak > 0 and w0 >= ACTIVE_FRACTION * peak)


def _too_long_or_short(wave_active: float, example_active: float, partial: bool) -> bool:
    """True when the active times are too different to be the same action.

    This keeps a double cup (about twice the brewing) from being stretched to
    look like a single cup. A wave in progress is only checked for being too long.
    """
    if example_active <= 0 or wave_active <= 0:
        return False
    if wave_active > MAX_ACTIVE_RATIO * example_active:
        return True
    return not partial and example_active > MAX_ACTIVE_RATIO * wave_active


def example_score(wave: Wave, example: dict) -> float:
    """How far a wave is from an example, as a share of the limit (1.0 = just matches).

    Uses the curves when both have one, else the summary features.
    """
    if wave.curve and example.get("curve"):
        if _too_long_or_short(active_seconds(wave.curve), active_seconds(example["curve"]), partial=False):
            return math.inf
        return curve_distance(wave.curve, example["curve"]) / MAX_CURVE_DISTANCE
    return distance(wave.features, example) / MAX_DISTANCE


def partial_candidates(curve: list[list[float]], profiles: dict[str, Profile]) -> dict[str, float]:
    """Profiles a wave still in progress can be so far, with their best score (<= 1).

    Only examples with a curve take part; the wave is compared with the
    best-fitting beginning of each example.
    """
    found: dict[str, float] = {}
    active = active_seconds(curve)
    for p in profiles.values():
        for ex in p.examples:
            if not ex.get("curve"):
                continue
            if _too_long_or_short(active, active_seconds(ex["curve"]), partial=True):
                continue
            score = curve_distance(curve, ex["curve"], open_end=True) / MAX_CURVE_DISTANCE
            if score <= 1.0 and score < found.get(p.name, math.inf):
                found[p.name] = score
    return found


def sure_profile(curve: list[list[float]], profiles: dict[str, Profile]) -> str | None:
    """The one profile a wave in progress can still be, once enough of it is seen.

    None while several profiles fit (a double cup starts like a single cup) or
    while too little of the wave has run.
    """
    found = partial_candidates(curve, profiles)
    if len(found) != 1:
        return None
    (name,) = found
    shortest = min((active_seconds(ex["curve"]) for ex in profiles[name].examples if ex.get("curve")), default=0.0)
    return name if active_seconds(curve) >= SURE_MIN_FRACTION * shortest else None


def drink_on_its_way(curve: list[list[float]], profiles: dict[str, Profile]) -> bool | None:
    """Whether a wave in progress is a drink, before it is known which one.

    True once every profile it can still be is drinkable and enough of it has run
    (a cup that may still become a double cup is a drink either way). False as soon
    as a non-drink profile (power-up, rinse) can still be it. None while nothing fits
    yet or too little has run.
    """
    found = partial_candidates(curve, profiles)
    if not found:
        return None
    if not all(profiles[name].brewing for name in found):
        return False
    shortest = min(
        (active_seconds(ex["curve"]) for name in found for ex in profiles[name].examples if ex.get("curve")),
        default=0.0,
    )
    return True if active_seconds(curve) >= SURE_MIN_FRACTION * shortest else None


def match(wave: Wave, profiles: dict[str, Profile], phase_fits: list[str] | None = None) -> None:
    """Set wave.profile/distance from the nearest example (None if none is close).

    A profile is only a candidate when the wave reaches the profile's floor (its
    minimum power, or half its smallest example peak), so idle blips never match.
    wave.distance is the nearest score: 0 is identical, up to 1 matches.

    phase_fits breaks ties between curves that look alike (a cup and an espresso):
    when the nearest profile does not fit the wave's times per level but another
    matching profile does, that one wins.
    """
    scores: dict[str, float] = {}
    peak = wave.features["peak_w"]
    for p in profiles.values():
        if peak < p.floor_w:
            continue
        for ex in p.examples:
            scores[p.name] = min(scores.get(p.name, math.inf), example_score(wave, ex))
    wave.source = "auto"
    best_name = min(scores, key=scores.get, default=None)
    if best_name is None or math.isinf(scores[best_name]):
        wave.profile, wave.distance = None, None
        return
    if phase_fits is not None and best_name not in phase_fits:
        fitting = [n for n in phase_fits if scores.get(n, math.inf) <= 1.0]
        best_name = min(fitting, key=scores.get, default=best_name)
    best = scores[best_name]
    wave.distance = round(best, 3)
    wave.profile = best_name if best <= 1.0 else None


EXPORT_FORMAT = "coffee_brew_detector.profile"
EXPORT_VERSION = 2  # 2: brewing + counters; 1 (still read): drink + counter + count


def counters_from(name: str, data: dict) -> dict[str, int]:
    """The counters of stored or exported profile data, also in the old counter + count form."""
    if data.get("counters") is not None:
        return clean_counters(data["counters"])
    counter, count = data.get("counter"), data.get("count", 1)
    if counter is None and count == 1 and not isinstance(count, bool):
        return {}
    if counter is not None and (not isinstance(counter, str) or not counter.strip()):
        raise ValueError("counter must be a name")
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("count must be a whole number of 1 or more")
    return {(counter or name).strip(): count}


def clean_counters(counters: object) -> dict[str, int]:
    """A valid {counter name: amount} map, or ValueError."""
    if not isinstance(counters, dict) or not counters:
        raise ValueError("counters must map counter names to amounts")
    clean = {}
    for key, amount in counters.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("counters must map counter names to amounts")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 1:
            raise ValueError("each counter amount must be a whole number of 1 or more")
        clean[key.strip()] = amount
    return clean


def _stored_example_ok(example: object) -> bool:
    """False for an example damaged by an old import: storage wrote its NaN or Infinity as null."""
    if not isinstance(example, dict):
        return False
    curve = example.get("curve")
    if curve is not None and not (
        isinstance(curve, list) and all(isinstance(p, list | tuple) and all(_is_number(x) for x in p) for p in curve)
    ):
        return False
    return all(_is_number(v) for k, v in example.items() if k != "curve" and v is not None) and _is_number(
        example.get("peak_w")
    )


def profile_from_stored(name: str, data: dict) -> Profile:
    """A profile from the integration's storage, also when saved by an older version."""
    return Profile(
        name=name,
        brewing=bool(data.get("brewing", data.get("drink", False))),
        examples=[ex for ex in data.get("examples", []) if _stored_example_ok(ex)],
        min_power_w=data.get("min_power_w"),
        settle_s=data.get("settle_s"),
        counters={} if data.get("counters") == {} else counters_from(name, data),  # {} = its own counter
    )


def export_profile(p: Profile) -> dict:
    """A profile as portable data; import_profile_data reads it back."""
    return {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "name": p.name,
        "brewing": p.brewing,
        "min_power_w": p.min_power_w,
        "settle_s": p.settle_s,
        "counters": p.amounts,
        "examples": [dict(ex) for ex in p.examples],
    }


def _is_number(value: object) -> bool:
    """A real number: not a bool, and not NaN or Infinity (storage would turn those into null)."""
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _optional_number(data: dict, key: str) -> float | None:
    value = data.get(key)
    if value is None:
        return None
    if not _is_number(value) or value < 0:
        raise ValueError(f"{key} must be a number of 0 or more")
    return float(value)


def clean_curve(value: object) -> list[list[float]]:
    """A valid [[seconds, watts], ...] curve, or ValueError."""
    ok = isinstance(value, list) and len(value) >= 2
    points = []
    for point in value if ok else []:
        if not isinstance(point, list | tuple) or len(point) != 2 or not all(_is_number(x) for x in point):
            ok = False
            break
        points.append([float(point[0]), float(point[1])])
    if not ok or any(b[0] < a[0] for a, b in pairwise(points)):
        raise ValueError("A curve must be a list of at least 2 [seconds, watts] pairs of numbers in time order")
    return points


def import_profile_data(data: object, name: str | None = None) -> Profile:
    """Read exported profile data. Raises ValueError when it is not valid."""
    if not isinstance(data, dict) or data.get("format") != EXPORT_FORMAT:
        raise ValueError(f"Not an exported profile (format must be {EXPORT_FORMAT})")
    if data.get("version") not in (1, EXPORT_VERSION):
        raise ValueError(
            f"Unsupported profile version {data.get('version')}; this version reads 1 and {EXPORT_VERSION}"
        )
    name = (name or data.get("name") or "").strip()
    if not name:
        raise ValueError("The profile has no name")
    examples = data.get("examples")
    if not isinstance(examples, list) or not examples:
        raise ValueError("The profile has no examples")
    clean = []
    for ex in examples:
        if not isinstance(ex, dict) or not isinstance(ex.get("peak_w"), int | float):
            raise ValueError("Each example needs at least peak_w")
        if any(isinstance(v, float) and not math.isfinite(v) for v in ex.values()):
            raise ValueError("Example numbers cannot be NaN or Infinity")
        item: dict = {k: float(v) for k, v in ex.items() if _is_number(v)}
        if "curve" in ex:
            item["curve"] = clean_curve(ex["curve"])
        clean.append(item)
    counters = counters_from(name, data)
    if counters == {name: 1}:
        counters = {}
    return Profile(
        name=name,
        brewing=bool(data.get("brewing", data.get("drink", False))),
        examples=clean,
        min_power_w=_optional_number(data, "min_power_w"),
        settle_s=_optional_number(data, "settle_s"),
        counters=counters,
    )


def idle_gaps(curve: list[list[float]], start_w: float, min_gap_s: float = SPLIT_GAP_S) -> list[tuple[float, float]]:
    """(start, end) seconds of the idle stretches inside a curve that last at least min_gap_s."""
    gaps, gap_start = [], None
    for t, w in curve:
        if w < start_w:
            gap_start = t if gap_start is None else gap_start
        else:
            if gap_start is not None and t - gap_start >= min_gap_s:
                gaps.append((gap_start, t))
            gap_start = None
    return gaps


def cut(curve: list[list[float]], start: float, end: float, start_w: float) -> tuple[float, list[list[float]]]:
    """The active part of a curve between start and end seconds: (its offset, the part rebased to 0 s)."""
    part = [p for p in curve if start <= p[0] < end]
    active = [i for i, (_, w) in enumerate(part) if w >= start_w]
    if not active:
        return 0.0, []
    part = part[active[0] : active[-1] + 1]
    offset = part[0][0]
    return offset, [[round(t - offset, 1), w] for t, w in part]


def _part_wave(whole: Wave, offset: float, curve: list[list[float]], since_prev: float, start_w: float) -> Wave:
    started = whole.started + offset
    samples = [(started + t, w) for t, w in curve]
    return Wave(
        id=uuid.uuid4().hex[:12],
        started=started,
        ended=samples[-1][0],
        curve=curve,
        features=wave_features(samples, since_prev, start_w),
    )


def split_match(wave: Wave, profiles: dict[str, Profile], start_w: float) -> list[Wave] | None:
    """Split an unrecognised wave at its idle gaps into parts that each match a profile.

    Two actions close together (a power-up and a cup 20 s apart) end up in one
    wave. The fewest cuts win; with the same number of parts, the lowest total
    distance. None when no split makes every part match.
    """
    gaps = idle_gaps(wave.curve, start_w)
    for cuts in range(1, min(len(gaps), MAX_SPLIT_PARTS - 1) + 1):
        best, best_total = None, math.inf
        for chosen in combinations(gaps, cuts):
            bounds = [0.0, *(x for gap in chosen for x in gap), math.inf]
            parts, prev_end = [], None
            for start, end in zip(bounds[0::2], bounds[1::2], strict=True):
                offset, curve = cut(wave.curve, start, end, start_w)
                if len(curve) < 2:
                    break
                since_prev = (
                    wave.features.get("since_prev_s", SINCE_PREV_CAP_S) if prev_end is None else offset - prev_end
                )
                part = _part_wave(wave, offset, curve, since_prev, start_w)
                match(part, profiles)
                if part.profile is None:
                    break
                part.source = "split"
                parts.append(part)
                prev_end = offset + curve[-1][0]
            else:
                total = sum(p.distance or 0.0 for p in parts)
                if total < best_total:
                    best, best_total = parts, total
        if best:
            return best
    return None


def current_part(curve: list[list[float]], profiles: dict[str, Profile], start_w: float) -> list[list[float]]:
    """The part of a wave in progress to name: after its last long idle gap, when what came before is done.

    What came before counts as done when it matches a profile on its own (a
    power-up before a cup); otherwise the whole wave is the part (a power-up's own
    pause, where the first half alone is nothing).
    """
    gaps = idle_gaps(curve, start_w)
    if not gaps:
        return curve
    gap_start, gap_end = gaps[-1]
    _, head = cut(curve, 0.0, gap_start, start_w)
    _, tail = cut(curve, gap_end, math.inf, start_w)
    if len(head) < 2 or len(tail) < 2:
        return curve
    probe = Wave(
        id="", started=0.0, ended=head[-1][0], curve=head, features=wave_features(head, SINCE_PREV_CAP_S, start_w)
    )
    match(probe, profiles)
    return tail if probe.profile else curve


def is_drink(wave: Wave, profiles: dict[str, Profile]) -> bool:
    p = profiles.get(wave.profile) if wave.profile else None
    return bool(p and p.brewing)


def drink_counters(profiles: dict[str, Profile]) -> set[str]:
    """Counters that count drinks: those a brewing profile adds to on its own.

    "Power up + cup" adds to Power up and Cup, but only Cup is a drink counter,
    because the Cup profile (brewing) adds to Cup alone.
    """
    return {next(iter(p.amounts)) for p in profiles.values() if p.brewing and len(p.amounts) == 1}


# ---- entry points for a worker thread ------------------------------------
# The matching below is CPU heavy (dtw_gap compares every pair of curve points
# with every example), so Home Assistant runs it in its executor. These
# functions only read their arguments: pass a snapshot of the profiles.


def snapshot_profiles(profiles: dict[str, Profile]) -> dict[str, Profile]:
    """A copy of the profiles that later changes (a new example, a deleted profile) do not reach."""
    return {name: replace(p, examples=list(p.examples), counters=dict(p.counters)) for name, p in profiles.items()}


def classify(
    wave: Wave, profiles: dict[str, Profile], start_w: float, split: bool, model: PhaseModel | None = None
) -> list[Wave] | None:
    """Match a finished wave (sets wave.profile) and, when nothing matched and split is True, try to split it.

    With a phase model, the wave also gets its times per level and the profiles they fit.
    A wave that matched a profile whose times it does not fit is also tried as a split:
    a cold machine's heat-up, a pause and then a drink can look enough like the drink
    alone, and the power-up would not be counted. When every part matches, the parts
    are counted and the wave itself is not (its profile is cleared).
    """
    if model is not None and model.times:
        seconds, _ = model.seconds(wave.curve)
        wave.levels = [round(s, 1) for s in seconds]
        wave.phase_fits = fits(model, wave.curve)
    match(wave, profiles, wave.phase_fits)
    if not split:
        return None
    if not wave.profile:
        return split_match(wave, profiles, start_w)
    if model is not None and wave.profile in model.times and wave.profile not in (wave.phase_fits or []):
        parts = split_match(wave, profiles, start_w)
        if parts and len(parts) > 1:
            wave.profile = None
            return parts
    return None


@dataclass(slots=True)
class Live:
    """What a wave in progress can still be, by its times per level (see phases.py)."""

    candidates: list[str]
    levels: list[float]  # seconds at each level so far, of the part being named
    level: int  # the level right now

    def drink(self, profiles: dict[str, Profile]) -> bool | None:
        """True when only drinks are left, False when only non-drinks, None when mixed or nothing."""
        kinds = {profiles[n].brewing for n in self.candidates if n in profiles}
        return next(iter(kinds)) if len(kinds) == 1 else None


def live_view(curve: list[list[float]], profiles: dict[str, Profile], start_w: float, model: PhaseModel) -> Live:
    """The profiles a wave in progress can still be.

    Looks at the part after an earlier action (current_part). When nothing fits
    the whole part, it tries what came after the last idle gap: a drink on a cold
    machine starts with a heat-up that alone is not a profile.
    """
    part = current_part(curve, profiles, start_w)
    candidates = still_possible(model, part)
    if not candidates:
        gaps = idle_gaps(part, start_w, min_gap_s=IDLE_RESTART_S)
        if gaps:
            _, tail = cut(part, gaps[-1][1], math.inf, start_w)
            if len(tail) >= 2:
                part, candidates = tail, still_possible(model, tail)
    seconds, _ = model.seconds(part)
    return Live(candidates, [round(s, 1) for s in seconds], model.level(curve[-1][1]) if curve else 0)


def early_verdict(
    curve: list[list[float]], profiles: dict[str, Profile], start_w: float, model: PhaseModel | None = None
) -> tuple[str | None, bool | None, Live | None]:
    """For a wave in progress: the only profile the curve still fits (or None), whether only
    drinks fit, and, with a phase model, what the times per level still allow."""
    part = current_part(curve, profiles, start_w)
    if model is None or not model.times:
        return sure_profile(part, profiles), drink_on_its_way(part, profiles), None
    live = live_view(curve, profiles, start_w, model)
    return sure_profile(part, profiles), live.drink(profiles), live

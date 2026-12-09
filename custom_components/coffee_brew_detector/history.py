"""Waves from readings that were not seen live: a bare curve in a file, or recorded history.

Both go through the live WaveDetector, so a wave is cut and trimmed the same way as when
it runs: idle before and after is dropped, and the time starts at 0. Readings are held
until the next one (the recorder only stores changes) and laid on the 0.5 s grid of live
detection. No Home Assistant imports.
"""

from __future__ import annotations

from dataclasses import replace
import math

try:
    from .detector import (
        Profile,
        Wave,
        WaveDetector,
        classify,
        clean_curve,
        example_score,
        snapshot_profiles,
    )
    from .phases import PhaseModel
except ImportError:  # loaded as a plain module by the tests and tools/
    from phases import PhaseModel  # type: ignore[no-redef]

    from detector import (  # type: ignore[no-redef]
        Profile,
        Wave,
        WaveDetector,
        classify,
        clean_curve,
        example_score,
        snapshot_profiles,
    )

GRID_S = 0.5  # same step as the live polling
MAX_RANGE_S = 7200.0  # history is read for at most this long at once
DEFAULT_INTERVAL_S = 0.5  # seconds between the values of a plain list of watts
IDLE_EDGE_FRACTION = 0.05  # the quiet readings at the edges of a range are those below this share of its peak
IDLE_PERCENTILE = 0.9  # the idle level is this share of them, so the tail of a wave in the edge does not count
MIN_EDGE_S = 3.0  # ...and the idle level is only taken from them when they last at least this long
MIN_PEAK_FOR_IDLE_W = 100.0  # ...and the range has a real wave (a range of only noise says nothing about idle)


def on_grid(readings: list[tuple[float, float]], start: float, end: float, step: float = GRID_S):
    """(time, watts) every `step` seconds from `start` to `end`, each holding the last reading."""
    out: list[tuple[float, float]] = []
    watts: float | None = None
    i = 0
    t = start
    while t <= end:
        while i < len(readings) and readings[i][0] <= t:
            watts = readings[i][1]
            i += 1
        if watts is not None:
            out.append((t, watts))
        t += step
    return out


def idle_level(readings: list[tuple[float, float]], step: float = GRID_S) -> float | None:
    """The noise level of the idle machine: the 90th percentile of the quiet readings at the start and end of a range.

    Quiet = below IDLE_EDGE_FRACTION of the range's peak. None when the range has no real
    wave, or less than MIN_EDGE_S of quiet at its edges, so the caller keeps its own level.
    """
    clean = sorted((t, w) for t, w in readings if math.isfinite(t) and math.isfinite(w) and w >= 0)
    if len(clean) < 2:
        return None
    grid = on_grid(clean, clean[0][0], clean[-1][0], step)
    top = max(w for _, w in grid)
    if top < MIN_PEAK_FOR_IDLE_W:
        return None
    limit = IDLE_EDGE_FRACTION * top
    lead, trail = [], []
    for _, w in grid:
        if w >= limit:
            break
        lead.append(w)
    for _, w in reversed(grid):
        if w >= limit:
            break
        trail.append(w)
    if (len(lead) + len(trail)) * step < MIN_EDGE_S:
        return None
    quiet = sorted(lead + trail)
    return quiet[int(IDLE_PERCENTILE * (len(quiet) - 1))]


def waves_from_readings(
    readings: list[tuple[float, float]], start_w: float, quiet_s: float, step: float = GRID_S
) -> list[Wave]:
    """Every wave in readings [(seconds, watts), ...], sorted by time and without unusable values."""
    clean = sorted((t, w) for t, w in readings if math.isfinite(t) and math.isfinite(w) and w >= 0)
    if len(clean) < 2:
        return []
    detector = WaveDetector(start_w, quiet_s)
    waves = []
    grid = on_grid(clean, clean[0][0], clean[-1][0], step)
    for ts, watts in grid:
        if wave := detector.feed(ts, watts):
            waves.append(wave)
    if detector.active and (wave := detector.flush(grid[-1][0] + quiet_s)):
        waves.append(wave)
    return waves


def _readings(data: dict) -> list[list[list[float]]]:
    """The curves in bare wave data: curve, curves, or watts with an optional interval."""
    given = [key for key in ("curve", "curves", "watts") if key in data]
    if len(given) != 1:
        raise ValueError("Give exactly one of curve, curves or watts")
    if given[0] == "curve":
        return [clean_curve(data["curve"])]
    if given[0] == "curves":
        if not isinstance(data["curves"], list) or not data["curves"]:
            raise ValueError("curves must be a list of curves")
        return [clean_curve(c) for c in data["curves"]]
    interval = data.get("interval", DEFAULT_INTERVAL_S)
    watts = data["watts"]
    if isinstance(interval, bool) or not isinstance(interval, int | float) or interval <= 0:
        raise ValueError("interval must be a number of seconds above 0")
    if not isinstance(watts, list) or any(isinstance(w, bool) or not isinstance(w, int | float) for w in watts):
        raise ValueError("watts must be a list of numbers")
    return [clean_curve([[i * interval, w] for i, w in enumerate(watts)])]


def bare_waves(data: dict, start_w: float, quiet_s: float) -> list[Wave]:
    """One wave per curve in bare wave data. Raises ValueError when a curve holds none or several waves."""
    waves = []
    for number, points in enumerate(_readings(data), start=1):
        found = waves_from_readings([(t, w) for t, w in points], start_w, quiet_s)
        if len(found) != 1:
            raise ValueError(
                f"Curve {number} holds {len(found)} waves, not 1 (it must rise above {start_w:g} W and stay "
                f"below it for under {quiet_s:g} s inside)"
            )
        waves.append(found[0])
    return waves


def example_of(wave: Wave) -> dict:
    """A profile example: the wave's features and curve."""
    return {**wave.features, "curve": [list(p) for p in wave.curve]}


def describe(wave: Wave, profiles: dict[str, Profile], start_w: float, model: PhaseModel | None) -> dict:
    """What a wave is: its numbers, how near each profile's examples are (1 = just matches), what the detector says."""
    snapshot = snapshot_profiles(profiles)
    scores = {}
    for p in snapshot.values():
        if wave.features["peak_w"] < p.floor_w:
            continue
        best = min((example_score(wave, ex) for ex in p.examples), default=math.inf)
        if math.isfinite(best):
            scores[p.name] = round(best, 2)
    check = replace(wave)
    parts = classify(check, snapshot, start_w, True, model)
    would_pick = [part.profile for part in parts] if parts else check.profile
    seconds = [round(s, 1) for s in model.seconds(wave.curve)[0]] if model is not None and model.times else None
    return {
        "duration_s": wave.features["duration_s"],
        "peak_w": wave.features["peak_w"],
        "points": len(wave.curve),
        "seconds_per_level": seconds,
        "scores": dict(sorted(scores.items(), key=lambda item: item[1])),
        "detector_would_pick": would_pick,
    }

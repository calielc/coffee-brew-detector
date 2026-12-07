"""Phases: how long a wave stays at each power level, and which profiles that still allows.

A coffee maker works in steps (grinding, pre-heating, pumping with the heater
on, full heating at power-up), each at its own power level and for about the
same time every run. Measured on a real machine:

    Rinsing off   L1 6 s
    Power up      L1 3-7 s, L2 13-16 s, L4 13-15 s (L4 from 1-2 s after the start)
    Espresso      L1 8-10 s, L2 9-10 s, L3 16-18 s
    Cup           L1 7-12 s, L2 4-12 s, L3 27-35 s

The levels are learned, not hard-coded: the readings of all examples form a few
clusters (here about 100, 600, 1250 and 1800 W) and the level boundaries sit in
the gaps between them. Each profile learns, per level, the shortest and longest
time from its examples and from the waves it counted. The order of the steps is
not used: the start (grinding, pre-heating) shuffles a bit from run to run, the
time per level does not.

While a wave runs, the seconds per level only go up, so a profile drops out as
soon as the wave has spent clearly longer at some level than that profile ever
does (an espresso after about 22 s at the brew level), or, for a profile that uses
the highest level, has not reached it by the time it always does (a power-up
reaches full heat within 2 s). What is left is shown live: one profile, or only drinks
("brewing"). At the end of a wave the times must also be long enough.

No Home Assistant imports: tested on plain Python, and run in the executor.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from itertools import pairwise

LEVEL_BIN_FRACTION = 0.025  # histogram bins of 2.5% of the highest reading
MIN_LEVEL_SHARE = 0.04  # a level needs at least 4% of the readings
MIN_LEVEL_GAP = 0.2  # two levels are at least 20% of the highest reading apart
SLACK_S = 3.0  # a time per level may be this much outside what the profile does...
SLACK_FRACTION = 0.25  # ...or this share of it, whichever is more
TOP_MIN_S = 2.0  # a profile's top level is the highest one it stays at for at least this long
TOP_LATE_FACTOR = 1.5  # the top level must be reached within this many times the latest seen...
TOP_LATE_S = 3.0  # ...plus this many seconds
GOOD_DISTANCE = 0.6  # counted waves this close to an example also teach their profile's times...
ADMIT_SLACK_FACTOR = 1.0  # ...when their times are within the slack of the examples' times


@dataclass(slots=True)
class Times:
    """A profile's shortest and longest seconds per level (index 0 = idle, not used)."""

    low: list[float]
    high: list[float]
    top: int = 0  # highest level it stays at for TOP_MIN_S
    top_by_s: float = 0.0  # latest seen time from the start until the top level is reached
    samples: int = 0

    def add(self, seconds: list[float], first: dict[int, float]) -> None:
        if self.samples == 0:
            self.low, self.high = list(seconds), list(seconds)
        else:
            self.low = [min(a, b) for a, b in zip(self.low, seconds, strict=True)]
            self.high = [max(a, b) for a, b in zip(self.high, seconds, strict=True)]
        self.samples += 1
        top = max((lvl for lvl, s in enumerate(seconds) if lvl and s >= TOP_MIN_S), default=0)
        if top > self.top:
            self.top, self.top_by_s = top, first.get(top, 0.0)
        elif top == self.top:
            self.top_by_s = max(self.top_by_s, first.get(top, 0.0))


@dataclass(slots=True)
class PhaseModel:
    floor_w: float
    bounds: list[float]  # watts between level 1|2, 2|3, ...
    times: dict[str, Times] = field(default_factory=dict)

    @property
    def levels(self) -> int:
        return len(self.bounds) + 2  # idle + one more than the boundaries

    def level(self, watts: float) -> int:
        if watts < self.floor_w:
            return 0
        return 1 + sum(1 for b in self.bounds if watts >= b)

    def seconds(self, curve: list[list[float]]) -> tuple[list[float], dict[int, float]]:
        """Seconds per level, and when each level was first reached (seconds from the start)."""
        out = [0.0] * self.levels
        first: dict[int, float] = {}
        if not curve:
            return out, first
        t0 = curve[0][0]
        step = curve[1][0] - curve[0][0] if len(curve) > 1 else 0.5
        for i, (t, w) in enumerate(curve):
            lvl = self.level(w)
            first.setdefault(lvl, t - t0)
            out[lvl] += (curve[i + 1][0] - t) if i + 1 < len(curve) else step
        return out, first


def slack(seconds: float) -> float:
    return max(SLACK_S, SLACK_FRACTION * seconds)


def learn_levels(curves: Iterable[list[list[float]]], floor_w: float) -> list[float]:
    """Boundaries between power levels: the gaps between the clusters of readings at or above floor_w."""
    readings = [w for curve in curves for _, w in curve if w >= floor_w]
    if not readings:
        return []
    top = max(readings)
    width = max(top * LEVEL_BIN_FRACTION, 1.0)
    bins = int(top // width) + 1
    counts = [0] * bins
    for w in readings:
        counts[min(int(w // width), bins - 1)] += 1
    smooth = [sum(counts[max(0, i - 1) : i + 2]) for i in range(bins)]
    need = MIN_LEVEL_SHARE * len(readings)
    peaks = [
        i
        for i in range(bins)
        if smooth[i] >= need
        and smooth[i] >= (smooth[i - 1] if i else 0)
        and smooth[i] > (smooth[i + 1] if i + 1 < bins else 0)
    ]
    kept: list[int] = []
    for i in sorted(peaks, key=lambda i: -smooth[i]):  # the biggest clusters first
        if all(abs(i - k) * width >= MIN_LEVEL_GAP * top for k in kept):
            kept.append(i)
    kept.sort()
    bounds = []
    for a, b in pairwise(kept):
        valley = min(range(a + 1, b), key=lambda i: smooth[i], default=(a + b) // 2)
        bounds.append(round((valley + 0.5) * width, 1))
    return bounds


def build_model(
    examples: dict[str, list[list[list[float]]]],
    counted: Iterable[tuple[str, float | None, list[list[float]]]],
    floor_w: float,
) -> PhaseModel:
    """Learn the levels from the example curves, and each profile's times per level.

    examples: profile name -> example curves. counted: (profile, distance, curve)
    of logged waves; those within GOOD_DISTANCE of an example widen their
    profile's times, so the model learns the natural spread.
    """
    model = PhaseModel(floor_w, learn_levels((c for cs in examples.values() for c in cs), floor_w))
    for name, curves in examples.items():
        for curve in curves:
            _learn(model, name, curve)
    from_examples = {name: replace(t, low=list(t.low), high=list(t.high)) for name, t in model.times.items()}
    for name, distance, curve in counted:
        if name not in from_examples or distance is None or distance > GOOD_DISTANCE or not curve:
            continue
        seconds, _ = model.seconds(curve)
        t = from_examples[name]
        if all(
            t.low[lvl] - ADMIT_SLACK_FACTOR * slack(t.low[lvl])
            <= s
            <= t.high[lvl] + ADMIT_SLACK_FACTOR * slack(t.high[lvl])
            for lvl, s in enumerate(seconds)
            if lvl
        ):  # a wave counted under the wrong profile does not teach it wrong times
            _learn(model, name, curve)
    return model


def _learn(model: PhaseModel, name: str, curve: list[list[float]]) -> None:
    seconds, first = model.seconds(curve)
    model.times.setdefault(name, Times([], [])).add(seconds, first)


def _within(t: Times, seconds: list[float], first: dict[int, float], elapsed: float | None, highest: int) -> bool:
    if any(s > t.high[lvl] + slack(t.high[lvl]) for lvl, s in enumerate(seconds) if lvl):
        return False
    if elapsed is not None and t.top == highest and t.top not in first:
        return elapsed <= t.top_by_s * TOP_LATE_FACTOR + TOP_LATE_S
    return True


def still_possible(model: PhaseModel, curve: list[list[float]]) -> list[str]:
    """Profiles a wave in progress can still be: no level is past the profile's longest
    time, and the profile's top level is reached in time."""
    seconds, first = model.seconds(curve)
    elapsed = curve[-1][0] - curve[0][0] if curve else 0.0
    highest = model.levels - 1
    return [name for name, t in model.times.items() if _within(t, seconds, first, elapsed, highest)]


def fits(model: PhaseModel, curve: list[list[float]]) -> list[str]:
    """Profiles a finished wave fits: every level's time within the profile's shortest and longest."""
    seconds, first = model.seconds(curve)
    return [
        name
        for name, t in model.times.items()
        if _within(t, seconds, first, None, model.levels - 1)
        and t.top in first
        and all(s >= t.low[lvl] - slack(t.low[lvl]) for lvl, s in enumerate(seconds) if lvl)
    ]


def level_now(model: PhaseModel, curve: list[list[float]]) -> int:
    return model.level(curve[-1][1]) if curve else 0

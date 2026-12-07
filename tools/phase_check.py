"""Replay the wave log of a coffee maker with phases (times per power level).

Usage: python tools/phase_check.py <config>/.storage/coffee_brew_detector.<entry_id>

Prints the learned levels and each profile's seconds per level, then per wave:
what it is counted as today, what it is counted as with phases, and what the
Current action sensor would have said while it ran (checked every 2 s).
Reads the storage file only; it never writes.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import sys

sys.path.insert(0, "custom_components/coffee_brew_detector")

from phases import build_model

from detector import Wave, classify, early_verdict, profile_from_stored

FLOOR_W = 10.0
CHECK_S = 2


def state(live, profiles) -> str:
    if live is None:
        return "starting"
    if not live.candidates:
        return "unknown"
    if len(live.candidates) == 1:
        return live.candidates[0]
    return "brewing" if live.drink(profiles) is True else "starting"


def main(path: str) -> None:
    data = json.loads(Path(path).read_text(encoding="utf-8"))["data"]
    profiles = {n: profile_from_stored(n, p) for n, p in data["profiles"].items()}
    waves = data["waves"]
    model = build_model(
        {n: [e["curve"] for e in p.examples if e.get("curve")] for n, p in profiles.items()},
        [(w.get("profile"), w.get("distance"), w.get("curve")) for w in waves if w.get("profile")],
        FLOOR_W,
    )
    print("level boundaries (W):", model.bounds)
    for name, t in model.times.items():
        ranges = " ".join(f"L{i}:{t.low[i]:.0f}-{t.high[i]:.0f}s" for i in range(1, model.levels) if t.high[i])
        print(f"  {name:18} {t.samples:3} waves  {ranges}")
    print()
    for w in waves:
        curve = w.get("curve") or []
        if len(curve) < 2:
            continue
        timeline, last = [], None
        for t in range(CHECK_S, int(curve[-1][0]) + CHECK_S, CHECK_S):
            part = [p for p in curve if p[0] <= t]
            if len(part) < 2:
                continue
            now = state(early_verdict(part, profiles, FLOOR_W, model)[2], profiles)
            if now != last:
                timeline.append(f"{t}s:{now}")
                last = now
        keys = ("id", "started", "ended", "curve", "features")
        today, with_phases = Wave(**{k: w[k] for k in keys}), Wave(**{k: w[k] for k in keys})
        classify(today, profiles, FLOOR_W, split=True)
        classify(with_phases, profiles, FLOOR_W, split=True, model=model)
        when = dt.datetime.fromtimestamp(w["started"]).strftime("%m-%d %H:%M")
        changed = "  <== changes" if with_phases.profile != today.profile else ""
        print(f"{when} {today.profile!s:16} -> {with_phases.profile!s:16} {' '.join(timeline)}{changed}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])

"""Teach profiles from early days (as if recorded), then check matching on later days."""

import datetime as dt
import json
from pathlib import Path
import sys

sys.path.insert(0, "custom_components/coffee_brew_detector")
from detector import HEATER_W, POWERUP_W, Profile, WaveDetector, match


def truth(f):  # the old rule classifier, used as the reference label
    if f["peak_w"] >= POWERUP_W:
        return "Heating up"
    if f["start_w"] >= HEATER_W:
        return "Preheat"
    if f["above_heater_s"] > 0:
        return "Espresso" if f["energy_wh"] < 7 else "Cup"
    return None


N = int(__import__("os").environ.get("N", "3"))
waves = []
for path in sys.argv[1:]:
    det = WaveDetector()
    for ts, w in json.loads(Path(path).read_text()):
        for wv in (det.flush(ts), det.feed(ts, w)):
            if wv and wv.features["peak_w"] >= 300:
                waves.append(wv)
waves.sort(key=lambda w: w.started)
cut = dt.datetime(2026, 11, 21, tzinfo=dt.UTC).timestamp()
profiles = {}
for w in waves:
    t = truth(w.features)
    if w.started < cut and t:
        p = profiles.setdefault(t, Profile(name=t, drink=t in ("Cup", "Espresso")))
        if len(p.examples) < N:
            p.examples.append(w.features)
print({n: len(p.examples) for n, p in profiles.items()})
ok = bad = 0
for w in waves:
    if w.started < cut:
        continue
    match(w, profiles)
    t = truth(w.features)
    if t is None and w.profile is None:
        continue
    good = w.profile == t
    ok += good
    bad += not good
    if not good:
        print(
            "MISMATCH",
            dt.datetime.fromtimestamp(w.started).strftime("%d %H:%M"),
            "expected",
            t,
            "got",
            w.profile,
            w.distance,
        )
print(f"matched {ok}, wrong {bad}")

"""Replay recorded power samples through the detector (no Home Assistant needed)."""

import datetime as dt
import json
from pathlib import Path
import sys

sys.path.insert(0, "custom_components/coffee_brew_detector")
from detector import WaveDetector, is_drink, match

pts = json.loads(Path(sys.argv[1]).read_text())
det = WaveDetector()
profiles = {}
days = {}
for ts, w in pts:
    for wave in (det.flush(ts), det.feed(ts, w)):
        if wave is None:
            continue
        match(wave, profiles)
        t = dt.datetime.fromtimestamp(wave.started, dt.timezone(dt.timedelta(hours=1)))
        if wave.features["peak_w"] < 300:
            continue
        drink = is_drink(wave, profiles)
        days.setdefault(t.date(), []).append(wave.profile if drink else None)
        print(t.strftime("%d %H:%M"), (wave.profile or "?").ljust(9), "DRINK" if drink else "     ", wave.features)
print({str(k): sum(1 for x in v if x) for k, v in days.items()})

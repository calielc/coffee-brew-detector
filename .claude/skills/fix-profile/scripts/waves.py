"""Read Coffee Brew Detector waves and profiles from its Home Assistant storage file (read-only).

Commands (all print JSON):
  list     --storage PATH [--last N]                 latest waves, newest last
  compare  --storage PATH --wave ID --profile NAME   the wave against each example of a profile
  example  --storage PATH --wave ID --profile NAME   import_profile data that adds the wave as an example

PATH is the storage file (<config>/.storage/coffee_brew_detector.<entry_id>) or the Home Assistant
config folder; with several coffee makers in a config folder, give the file.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "custom_components" / "coffee_brew_detector"))

from detector import (
    EXPORT_FORMAT,
    EXPORT_VERSION,
    MAX_CURVE_DISTANCE,
    active_seconds,
    curve_distance,
)


def load(storage: str) -> dict:
    path = Path(storage)
    if path.is_dir():
        found = sorted((path / ".storage").glob("coffee_brew_detector.*")) or sorted(
            path.glob("coffee_brew_detector.*")
        )
        if len(found) != 1:
            raise SystemExit(f"Give the storage file: found {len(found)} coffee_brew_detector files in {path}")
        path = found[0]
    return json.loads(path.read_text(encoding="utf-8"))["data"]


def _summary(wave: dict) -> dict:
    f = wave["features"]
    return {
        "id": wave["id"],
        "started_utc": datetime.fromtimestamp(wave["started"], UTC).isoformat(timespec="seconds"),
        "profile": wave["profile"],
        "distance": wave["distance"],
        "counted": wave["counted"],
        "source": wave["source"],
        "peak_w": f["peak_w"],
        "energy_wh": f["energy_wh"],
        "duration_s": f["duration_s"],
    }


def list_waves(data: dict, last: int = 10) -> list[dict]:
    return [_summary(w) for w in data["waves"][-last:]]


def _wave(data: dict, wave_id: str) -> dict:
    for w in data["waves"]:
        if w["id"] == wave_id:
            return w
    raise SystemExit(f"No wave with id {wave_id}")


def _profile(data: dict, name: str) -> dict:
    if name not in data["profiles"]:
        raise SystemExit(f"No profile named {name}; profiles: {', '.join(data['profiles'])}")
    return data["profiles"][name]


def compare(data: dict, wave_id: str, profile: str) -> dict:
    wave, p = _wave(data, wave_id), _profile(data, profile)
    examples = []
    for i, ex in enumerate(p["examples"]):
        curve = ex.get("curve")
        if not curve:
            examples.append({"example": i, "curve": False})
            continue
        dist = curve_distance(wave["curve"], curve)
        examples.append(
            {
                "example": i,
                "curve": True,
                "score": round(dist / MAX_CURVE_DISTANCE, 3),  # up to 1.0 matches
                "matches": dist <= MAX_CURVE_DISTANCE,
                "active_s": round(active_seconds(curve), 1),
                "first_points": curve[:6],
            }
        )
    return {
        "wave": _summary(wave),
        "wave_active_s": round(active_seconds(wave["curve"]), 1),
        "wave_first_points": wave["curve"][:6],
        "profile": profile,
        "examples": examples,
    }


def example(data: dict, wave_id: str, profile: str) -> dict:
    wave, p = _wave(data, wave_id), _profile(data, profile)
    return {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "name": profile,
        "drink": p["drink"],
        "min_power_w": p.get("min_power_w"),
        "settle_s": p.get("settle_s"),
        "counter": p.get("counter"),
        "count": p.get("count", 1),
        "examples": [{**wave["features"], "curve": wave["curve"]}],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["list", "compare", "example"])
    parser.add_argument("--storage", required=True)
    parser.add_argument("--last", type=int, default=10)
    parser.add_argument("--wave")
    parser.add_argument("--profile")
    args = parser.parse_args(argv)
    data = load(args.storage)
    if args.command == "list":
        result: object = list_waves(data, args.last)
    else:
        if not args.wave or not args.profile:
            parser.error(f"{args.command} needs --wave and --profile")
        result = (compare if args.command == "compare" else example)(data, args.wave, args.profile)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

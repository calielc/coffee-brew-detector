"""The fix-profile skill's script (.claude/skills/fix-profile/scripts/waves.py)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from detector import import_profile_data

ROOT = Path(__file__).parent.parent
_spec = importlib.util.spec_from_file_location("waves", ROOT / ".claude/skills/fix-profile/scripts/waves.py")
waves = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(waves)

REAL = json.loads((Path(__file__).parent / "fixtures" / "real_waves.json").read_text())["waves"]


def _wave(wave_id, curve, profile=None):
    return {
        "id": wave_id,
        "started": 1_795_000_000.0,
        "ended": 1_795_000_060.0,
        "curve": curve,
        "features": {"peak_w": max(w for _, w in curve), "energy_wh": 1.0, "duration_s": curve[-1][0]},
        "profile": profile,
        "distance": None,
        "source": "auto",
        "counted": profile,
    }


@pytest.fixture
def storage(tmp_path):
    data = {
        "profiles": {
            "Cup": {
                "drink": True,
                "counter": None,
                "count": 1,
                "examples": [{"peak_w": 1353.0, "curve": REAL["cup_morning"]}],
            },
            "Double cup": {"drink": True, "counter": "Cup", "count": 2, "examples": []},
        },
        "waves": [_wave("a1", REAL["power_up_cold"], "Power up"), _wave("b2", REAL["cup_today"])],
    }
    folder = tmp_path / ".storage"
    folder.mkdir()
    (folder / "coffee_brew_detector.entry1").write_text(json.dumps({"version": 1, "data": data}))
    return tmp_path


def test_list_finds_the_file_in_the_config_folder(storage):
    listed = waves.list_waves(waves.load(str(storage)), last=1)
    assert [w["id"] for w in listed] == ["b2"]
    assert listed[0]["started_utc"].endswith("+00:00")


def test_compare_scores_like_the_integration(storage):
    result = waves.compare(waves.load(str(storage)), "b2", "Cup")
    (ex,) = result["examples"]
    assert ex["matches"] and ex["score"] < 1


def test_example_is_valid_import_data_and_keeps_the_counter(storage):
    data = waves.example(waves.load(str(storage)), "b2", "Double cup")
    profile = import_profile_data(data)
    assert (profile.name, profile.counter, profile.count) == ("Double cup", "Cup", 2)
    assert profile.examples[0]["curve"][0] == [0.0, 700.2]


def test_unknown_wave_or_profile(storage):
    data = waves.load(str(storage))
    with pytest.raises(SystemExit, match="No wave"):
        waves.compare(data, "zz", "Cup")
    with pytest.raises(SystemExit, match="No profile"):
        waves.example(data, "b2", "Latte")


def test_two_storage_files_need_the_file(storage):
    (storage / ".storage" / "coffee_brew_detector.entry2").write_text("{}")
    with pytest.raises(SystemExit, match="found 2"):
        waves.load(str(storage))

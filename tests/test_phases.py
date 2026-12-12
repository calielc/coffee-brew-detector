"""Phases: power levels learned from real waves, times per level, live elimination and the final check."""

from __future__ import annotations

import json
from pathlib import Path

from phases import build_model, fits, learn_levels, still_possible
import pytest

from detector import Profile, Wave, classify, early_verdict, wave_features

REAL = json.loads((Path(__file__).parent / "fixtures" / "real_waves.json").read_text(encoding="utf-8"))["waves"]
FLOOR = 10.0
EXAMPLES = {
    "Power up": [REAL["power_up_warm"], REAL["power_up_cold"]],
    "Cup": [REAL["cup_morning"], REAL["cup_today"]],
    "Rinsing off": [REAL["rinse_morning"], REAL["rinse_today"]],
    "Espresso": [REAL["espresso"], REAL["espresso_warm"]],
    "Double espresso": [REAL["double_espresso"]],
}


@pytest.fixture(scope="module")
def model():
    return build_model(EXAMPLES, [], FLOOR)


def until(curve, seconds):
    return [p for p in curve if p[0] <= seconds]


def test_levels_fall_between_the_clusters_of_readings(model):
    low, mid, high = model.bounds  # about 100 W | 600 W | 1250 W | 1800 W
    assert 200 < low < 550
    assert 700 < mid < 1150
    assert 1300 < high < 1700


def test_no_readings_no_levels():
    assert learn_levels([[[0.0, 2.0], [0.5, 3.0]]], FLOOR) == []


@pytest.mark.parametrize(
    ("wave", "expected"),
    [
        ("cup_long", ["Cup"]),
        ("espresso_counted_as_cup", ["Espresso"]),  # its brew level time is an espresso's
        ("power_up_then_cup", []),  # two actions: no single profile has these times
    ],
)
def test_a_finished_wave_fits_the_profiles_with_its_times(model, wave, expected):
    assert fits(model, REAL[wave]) == expected


def test_a_power_up_is_known_within_seconds(model):
    assert still_possible(model, until(REAL["power_up_warm"], 6)) == ["Power up"]


def test_a_cup_rules_out_the_power_up_and_the_rinse_early_and_the_espresso_later(model):
    cup = REAL["cup_long"]
    assert set(still_possible(model, until(cup, 10))) == {"Cup", "Espresso", "Double espresso"}  # only drinks: brewing
    assert still_possible(model, cup) == ["Cup"]  # past an espresso's time at the brew level


def test_a_wave_counted_under_the_wrong_profile_does_not_teach_it(model):
    taught = build_model(EXAMPLES, [("Cup", 0.3, REAL["espresso_counted_as_cup"])], FLOOR)
    assert taught.times["Cup"].samples == model.times["Cup"].samples
    widened = build_model(EXAMPLES, [("Cup", 0.3, REAL["cup_long"])], FLOOR)
    assert widened.times["Cup"].samples == model.times["Cup"].samples + 1


def _profiles():
    out = {}
    for name, curves in EXAMPLES.items():
        examples = [{**wave_features(c, 300, FLOOR), "curve": c} for c in curves]
        out[name] = Profile(name, name in ("Cup", "Espresso", "Double espresso"), examples)
    return out


def _wave(curve):
    return Wave(id="w", started=0.0, ended=curve[-1][0], curve=curve, features=wave_features(curve, 300, FLOOR))


def test_phases_break_a_tie_between_curves_that_look_alike(model):
    profiles = _profiles()
    plain, with_phases = _wave(REAL["espresso_counted_as_cup"]), _wave(REAL["espresso_counted_as_cup"])
    classify(plain, profiles, FLOOR, split=True)
    classify(with_phases, profiles, FLOOR, split=True, model=model)
    assert plain.profile == "Cup"  # the curves alone pick the cup
    assert with_phases.profile == "Espresso"
    assert with_phases.phase_fits == ["Espresso"]
    assert with_phases.levels[3] < 20  # seconds at the brew level


def test_phases_do_not_change_a_clear_match(model):
    wave = _wave(REAL["cup_long"])
    classify(wave, _profiles(), FLOOR, split=True, model=model)
    assert wave.profile == "Cup"


def test_early_verdict_says_brewing_then_names_the_cup(model):
    profiles = _profiles()
    _, drink, live = early_verdict(until(REAL["cup_long"], 10), profiles, FLOOR, model)
    assert drink is True and set(live.candidates) == {"Cup", "Espresso", "Double espresso"}
    _, drink, live = early_verdict(REAL["cup_long"], profiles, FLOOR, model)
    assert live.candidates == ["Cup"]
    _, drink, live = early_verdict(until(REAL["power_up_warm"], 6), profiles, FLOOR, model)
    assert drink is False and live.candidates == ["Power up"]


def test_without_a_model_early_verdict_uses_the_curves():
    _, _, live = early_verdict(until(REAL["cup_long"], 10), _profiles(), FLOOR)
    assert live is None


def test_a_cold_start_that_looks_like_a_double_espresso_is_split_into_power_up_and_cup(model):
    profiles = _profiles()
    plain, with_phases = _wave(REAL["cold_power_up_then_cup"]), _wave(REAL["cold_power_up_then_cup"])
    assert classify(plain, profiles, FLOOR, split=True) is None
    assert plain.profile == "Double espresso"  # the whole wave matches; the power-up is not counted
    parts = classify(with_phases, profiles, FLOOR, split=True, model=model)
    assert [p.profile for p in parts] == ["Power up", "Cup"]
    assert with_phases.profile is None  # the parts are counted, not the wave


def test_a_wave_that_fits_its_profile_is_not_split(model):
    wave = _wave(REAL["cup_long"])
    assert classify(wave, _profiles(), FLOOR, split=True, model=model) is None
    assert wave.profile == "Cup"

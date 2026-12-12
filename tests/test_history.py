"""Waves from readings: a bare curve in a file, or sparse recorder history."""

from __future__ import annotations

from history import bare_waves, describe, example_of, on_grid, waves_from_readings
import pytest

from detector import Profile

START_W = 10.0
QUIET_S = 30.0

# the recorder stores changes only: idle, a 20 s brew, idle again
SPARSE = [(100.0, 2.0), (105.0, 600.0), (110.0, 1300.0), (125.0, 2.0), (200.0, 2.0)]


def test_readings_are_held_on_the_half_second_grid():
    grid = on_grid([(0.0, 5.0), (1.2, 50.0)], 0.0, 2.0)
    assert grid == [(0.0, 5.0), (0.5, 5.0), (1.0, 5.0), (1.5, 50.0), (2.0, 50.0)]


def test_a_wave_is_cut_out_of_sparse_history_and_starts_at_zero():
    (wave,) = waves_from_readings(SPARSE, START_W, QUIET_S)
    assert wave.curve[0] == [0.0, 600.0]
    assert wave.features["peak_w"] == 1300.0
    assert wave.features["duration_s"] == 19.5  # 105 s to the last reading above idle; the idle around it is dropped
    assert all(w >= START_W for _, w in wave.curve[:-1])


def test_two_waves_far_apart_are_two_waves():
    readings = [(0.0, 2.0), (5.0, 900.0), (25.0, 2.0), (100.0, 900.0), (120.0, 2.0), (200.0, 2.0)]
    assert len(waves_from_readings(readings, START_W, QUIET_S)) == 2


def test_a_short_pause_inside_a_wave_does_not_split_it():
    readings = [(0.0, 900.0), (10.0, 2.0), (20.0, 900.0), (30.0, 2.0), (90.0, 2.0)]
    assert len(waves_from_readings(readings, START_W, QUIET_S)) == 1


def test_unusable_values_and_too_few_readings_give_nothing():
    assert waves_from_readings([(0.0, 900.0)], START_W, QUIET_S) == []
    nan = float("nan")
    assert waves_from_readings([(0.0, nan), (5.0, -3.0)], START_W, QUIET_S) == []


@pytest.mark.parametrize(
    "data", [{"curve": [[0, 2], [5, 900], [25, 900], [26, 2], [90, 2]]}, {"watts": [2, 900, 900, 2]}]
)
def test_a_bare_wave_is_cleaned_like_a_live_one(data):
    (wave,) = bare_waves(data, START_W, QUIET_S)
    assert wave.curve[0][0] == 0.0
    assert wave.curve[0][1] >= START_W
    assert example_of(wave)["curve"] == wave.curve


def test_watts_use_the_interval():
    (wave,) = bare_waves({"watts": [900, 900, 900], "interval": 2}, START_W, QUIET_S)
    assert wave.curve[-1][0] == 4.0


def test_curves_give_one_wave_each():
    one = [[0, 900], [10, 900]]
    assert len(bare_waves({"curves": [one, one]}, START_W, QUIET_S)) == 2


@pytest.mark.parametrize(
    ("data", "error"),
    [
        ({}, "exactly one"),
        ({"curve": [[0, 900], [1, 900]], "watts": [1, 2]}, "exactly one"),
        ({"curve": [[0, 900]]}, "at least 2"),
        ({"curves": []}, "list of curves"),
        ({"watts": [1, "x"]}, "numbers"),
        ({"watts": [900, 900], "interval": 0}, "interval"),
        ({"curve": [[0, 900], [10, 2], [100, 900], [110, 900]]}, "2 waves"),
        ({"curve": [[0, 2], [10, 3]]}, "0 waves"),
    ],
)
def test_bare_wave_errors_say_what_is_wrong(data, error):
    with pytest.raises(ValueError, match=error):
        bare_waves(data, START_W, QUIET_S)


def test_describe_scores_each_profile_and_says_what_the_detector_picks():
    (wave,) = waves_from_readings(SPARSE, START_W, QUIET_S)
    cup = Profile("Cup", True, [example_of(wave)])
    other = Profile("Rinse", False, [example_of(bare_waves({"watts": [900] * 4}, START_W, QUIET_S)[0])])
    info = describe(wave, {"Cup": cup, "Rinse": other}, START_W, None)
    assert info["scores"]["Cup"] == 0.0
    assert info["detector_would_pick"] == "Cup"
    assert info["duration_s"] == 19.5
    assert info["seconds_per_level"] is None  # no phase model yet


def test_a_real_wave_from_coarse_history_still_matches_its_profile():
    import json
    from pathlib import Path

    real = json.loads((Path(__file__).parent / "fixtures" / "real_waves.json").read_text(encoding="utf-8"))["waves"]
    cup = Profile("Cup", True, [{"curve": real["cup_morning"], "peak_w": 1300.0}])
    live = real["cup_long"]
    # the recorder keeps a reading about once per 1.5 s, and only when the value changed
    kept = [(1000.0 + t, w) for i, (t, w) in enumerate(live) if i % 3 == 0 and (i == 0 or w != live[i - 3][1])]
    readings = [(990.0, 2.0), *kept, (1000.0 + live[-1][0] + 60, 2.0)]
    (wave,) = waves_from_readings(readings, START_W, QUIET_S)
    info = describe(wave, {"Cup": cup}, START_W, None)
    assert info["scores"]["Cup"] <= 1.0
    assert info["detector_would_pick"] == "Cup"


NOISY = [(0.0, 12.0), (4.0, 9.0), (8.0, 12.0), (10.0, 900.0), (30.0, 12.0), (34.0, 9.0), (40.0, 11.0), (100.0, 11.0)]


def test_the_idle_level_is_the_noise_before_and_after_the_wave():
    from history import idle_level

    assert idle_level(NOISY) == 12.0


@pytest.mark.parametrize(
    "readings",
    [
        [(0.0, 12.0), (10.0, 9.0)],  # only noise: says nothing about idle
        [(0.0, 900.0), (20.0, 900.0), (21.0, 5.0)],  # no quiet at the start, one second at the end
        [(0.0, 2.0)],
    ],
)
def test_no_idle_level_without_a_wave_and_some_quiet_around_it(readings):
    from history import idle_level

    assert idle_level(readings) is None


def test_noise_above_the_usual_start_level_does_not_stretch_the_wave():
    # at the usual 10 W the 12 W noise would count as part of the wave
    assert waves_from_readings(NOISY, 10.0, QUIET_S)[0].features["duration_s"] > 25
    (wave,) = waves_from_readings(NOISY, 15.0, QUIET_S)
    assert wave.features["duration_s"] == 19.5


def test_the_tail_of_a_wave_at_the_edge_of_the_range_is_not_idle():
    from history import idle_level

    # real history (2026-12-09, sensor updates every ~6 s): the wave ends in an 88 W reading held for 6 s
    espresso = [(0.0, 0.0), (74.0, 22.15), (80.0, 601.0), (89.0, 889.8), (94.0, 1226.1), (106.0, 87.9)]
    quiet = [(112.0, 2.1), (118.0, 3.65), (123.0, 2.19), (138.0, 2.07), (153.0, 2.1), (168.0, 2.05)]
    assert 2.0 <= idle_level(espresso + quiet) <= 4.0  # not 88 W, which would cut the start of the next wave
    (wave,) = waves_from_readings(espresso + quiet, 10.0, QUIET_S)
    assert wave.features["peak_w"] == 1226.1 and wave.curve[0][1] == pytest.approx(22.15, abs=0.1)

"""Wave detection and matching. detector.py has no Home Assistant imports."""

from __future__ import annotations

import pytest

from conftest import curve
from detector import (
    EXPORT_FORMAT,
    QUIET_S,
    START_W,
    Profile,
    Wave,
    WaveDetector,
    count_peaks,
    distance,
    export_profile,
    import_profile_data,
    match,
    quiet_seconds,
    start_threshold,
    wave_features,
)

IDLE = 2.0
POWER_UP = ((3, 1800), (5, 1200), (17, 1.5), (10, 1200), (2, 40))  # burst, heat, 17 s valley, preheat
RINSE = ((5, 48), (3, 2), (5, 45))


def run(samples, detector: WaveDetector | None = None) -> list[Wave]:
    det = detector or WaveDetector()
    waves = []
    for ts, watts in samples:
        for wave in (det.flush(ts), det.feed(ts, watts)):
            if wave:
                waves.append(wave)
    return waves


def test_idle_makes_no_wave():
    assert run(curve((120, IDLE))) == []


def test_wave_with_peaks_and_valleys_stays_one_wave():
    waves = run(curve((10, IDLE), *POWER_UP, (40, IDLE)))
    assert len(waves) == 1
    f = waves[0].features
    assert f["peak_w"] == 1800
    assert f["peaks"] == 2
    assert f["longest_valley_s"] == pytest.approx(17, abs=0.5)


def test_valley_longer_than_quiet_time_splits_the_wave():
    waves = run(curve((10, IDLE), (10, 1200), (QUIET_S + 5, IDLE), (10, 1200), (40, IDLE)))
    assert len(waves) == 2


def test_learned_quiet_time_keeps_a_long_valley_together():
    profile = Profile("Long pause", drink=False, examples=[{"peak_w": 1200, "longest_valley_s": 45}])
    detector = WaveDetector(quiet_s=quiet_seconds({"Long pause": profile}))
    waves = run(curve((10, IDLE), (10, 1200), (45, IDLE), (10, 1200), (80, IDLE)), detector)
    assert len(waves) == 1


def test_trailing_idle_is_trimmed():
    (wave,) = run(curve((10, IDLE), (20, 1300), (40, IDLE)))
    assert wave.features["duration_s"] == pytest.approx(19.5)
    assert wave.curve[-1][1] == 1300


def test_wave_end_needs_quiet_time():
    det = WaveDetector()
    assert run(curve((10, 1300), (QUIET_S - 5, IDLE)), det) == []
    assert det.active


@pytest.mark.parametrize(
    ("watts", "peaks"),
    [
        ([0, 1800, 0], 1),
        ([0, 1800, 0, 1200, 0], 2),
        ([0, 1800, 700, 1800, 0], 1),  # dip stays above PEAK_LOW: one peak
        ([0, 1800, 300, 1800, 300, 1800], 3),
        ([], 0),
    ],
)
def test_count_peaks(watts, peaks):
    assert count_peaks(watts) == peaks


@pytest.mark.parametrize(("idle", "threshold"), [(None, START_W), (1.0, START_W), (2.4, 5.4), (9.0, 12.0)])
def test_start_threshold(idle, threshold):
    assert start_threshold(idle) == threshold


def test_quiet_seconds_default_and_learned():
    assert quiet_seconds({}) == QUIET_S
    p = Profile("x", False, [{"peak_w": 50, "longest_valley_s": 40}])
    assert quiet_seconds({"x": p}) == 50


def test_distance_skips_features_an_old_example_lacks():
    new = wave_features(curve((10, 1300)), since_prev_s=600)
    old = {k: v for k, v in new.items() if k not in ("peaks", "longest_valley_s")}
    assert distance(new, old) == 0


def _profile(name, samples, drink=False):
    (wave,) = run([*samples, *curve((40, IDLE), start=samples[-1][0] + 0.5)])
    return Profile(name, drink, [wave.features])


def test_match_finds_the_recorded_profile():
    rinse = _profile("Rinsing off", curve((10, IDLE), *RINSE))
    (again,) = run(curve((10, IDLE), *RINSE, (40, IDLE)))
    match(again, {"Rinsing off": rinse})
    assert again.profile == "Rinsing off"


def test_small_blip_never_matches_a_bigger_profile():
    rinse = _profile("Rinsing off", curve((10, IDLE), *RINSE))
    (blip,) = run(curve((10, IDLE), (2, 5.7), (40, IDLE)))
    match(blip, {"Rinsing off": rinse})
    assert blip.profile is None
    assert blip.distance is None


def test_far_wave_is_unknown():
    rinse = _profile("Rinsing off", curve((10, IDLE), *RINSE))
    (cup,) = run(curve((10, IDLE), (40, 1300), (40, IDLE)))
    match(cup, {"Rinsing off": rinse})
    assert cup.profile is None
    assert cup.distance > 2.5


def test_no_profiles_means_unknown():
    (wave,) = run(curve((10, IDLE), (20, 1300), (40, IDLE)))
    match(wave, {})
    assert wave.profile is None


def test_min_power_overrides_the_learned_floor():
    rinse = _profile("Rinsing off", curve((10, IDLE), *RINSE))
    assert rinse.floor_w == pytest.approx(24)
    rinse.min_power_w = 60
    (again,) = run(curve((10, IDLE), *RINSE, (40, IDLE)))
    match(again, {"Rinsing off": rinse})
    assert again.profile is None


def test_settle_time_raises_quiet_seconds():
    p = Profile("x", False, [{"peak_w": 50}], settle_s=90)
    assert quiet_seconds({"x": p}) == 90


@pytest.mark.parametrize(
    ("data", "error"),
    [
        ("nope", "format"),
        ({"format": "other"}, "format"),
        ({"format": EXPORT_FORMAT, "version": 99}, "version"),
        ({"format": EXPORT_FORMAT, "version": 1, "name": " "}, "name"),
        ({"format": EXPORT_FORMAT, "version": 1, "name": "x", "examples": []}, "examples"),
        ({"format": EXPORT_FORMAT, "version": 1, "name": "x", "examples": [{"energy_wh": 1}]}, "peak_w"),
        (
            {"format": EXPORT_FORMAT, "version": 1, "name": "x", "examples": [{"peak_w": 1}], "settle_s": -1},
            "settle_s",
        ),
    ],
)
def test_import_profile_data_rejects(data, error):
    with pytest.raises(ValueError, match=error):
        import_profile_data(data)


def test_export_import_round_trip():
    p = Profile("Cup", True, [{"peak_w": 1300.0, "energy_wh": 10.7}], min_power_w=100.0, settle_s=45.0)
    data = export_profile(p)
    assert import_profile_data(data) == p
    assert import_profile_data(data, name="Cup 2").name == "Cup 2"

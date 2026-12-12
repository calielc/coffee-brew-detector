"""Wave detection and matching. detector.py has no Home Assistant imports."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from conftest import curve
from detector import (
    EXPORT_FORMAT,
    MAX_CURVE_DISTANCE,
    QUIET_S,
    START_W,
    Profile,
    Wave,
    WaveDetector,
    count_peaks,
    current_part,
    curve_distance,
    cut,
    distance,
    drink_counters,
    drink_on_its_way,
    dtw_gap,
    export_profile,
    idle_gaps,
    import_profile_data,
    match,
    profile_from_stored,
    quiet_seconds,
    resample,
    split_match,
    start_threshold,
    sure_profile,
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
    profile = Profile("Long pause", brewing=False, examples=[{"peak_w": 1200, "longest_valley_s": 45}])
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


@pytest.mark.parametrize(("idle", "threshold"), [(None, START_W), (2.4, START_W), (5.3, START_W), (9.0, 12.0)])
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


def _profile(name, samples, brewing=False):
    (wave,) = run([*samples, *curve((40, IDLE), start=samples[-1][0] + 0.5)])
    return Profile(name, brewing, [wave.features])


def test_match_finds_the_recorded_profile():
    rinse = _profile("Rinsing off", curve((10, IDLE), *RINSE))
    (again,) = run(curve((10, IDLE), *RINSE, (40, IDLE)))
    match(again, {"Rinsing off": rinse})
    assert again.profile == "Rinsing off"


def test_small_blip_never_matches_a_bigger_profile():
    rinse = _profile("Rinsing off", curve((10, IDLE), *RINSE))
    (blip,) = run(curve((10, IDLE), (2, 15), (40, IDLE)))  # above the start threshold, below half the rinse
    match(blip, {"Rinsing off": rinse})
    assert blip.profile is None
    assert blip.distance is None


def test_far_wave_is_unknown():
    rinse = _profile("Rinsing off", curve((10, IDLE), *RINSE))
    (cup,) = run(curve((10, IDLE), (40, 1300), (40, IDLE)))
    match(cup, {"Rinsing off": rinse})
    assert cup.profile is None
    assert cup.distance == pytest.approx(4.603, abs=0.01)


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


def test_idle_twitches_below_ten_watts_do_not_start_a_wave():
    assert run(curve((10, IDLE), (1, 5.3), (5, IDLE), (1, 8.0), (40, IDLE))) == []


# ---- curve matching -------------------------------------------------------


def test_resample_holds_the_last_value():
    assert resample([[0, 1], [0.5, 2], [2.2, 5]]) == [1, 2, 2]


def _shape(*segments):
    """A relative curve [[seconds, watts], ...] from (seconds, watts) segments."""
    return [[round(t - 1_000_000.0, 1), w] for t, w in curve(*segments)]


def test_shifted_and_stretched_cups_match():
    cup = _shape((3, 600), (25, 1220), (3, 40))
    later_longer = _shape((6, 50), (3, 650), (31, 1200), (2, 30))
    assert curve_distance(cup, later_longer) < MAX_CURVE_DISTANCE


def test_cup_and_power_up_curves_differ():
    cup = _shape((3, 600), (25, 1220), (3, 40))
    power_up = _shape((14, 1810), (2, 280), (3, 2), (16, 620))
    assert curve_distance(cup, power_up) > MAX_CURVE_DISTANCE


def test_curves_of_very_different_length_never_match():
    assert math.isinf(dtw_gap([100.0] * 10, [100.0] * 30))


def test_match_prefers_curves_and_falls_back_to_features():
    (wave,) = run(curve((10, IDLE), (3, 600), (25, 1220), (40, IDLE)))
    with_curve = Profile("Cup", True, [{**wave.features, "curve": wave.curve}])
    features_only = Profile("Cup", True, [dict(wave.features)])
    for profile in (with_curve, features_only):
        match(wave, {"Cup": profile})
        assert wave.profile == "Cup"
        assert wave.distance == 0


REAL = json.loads((Path(__file__).parent / "fixtures" / "real_waves.json").read_text(encoding="utf-8"))["waves"]


@pytest.mark.parametrize(
    ("a", "b"),
    [("power_up_warm", "power_up_cold"), ("cup_morning", "cup_today"), ("rinse_morning", "rinse_today")],
)
def test_real_waves_of_one_kind_match(a, b):
    assert curve_distance(REAL[a], REAL[b]) < MAX_CURVE_DISTANCE


@pytest.mark.parametrize("a", ["power_up_warm", "power_up_cold"])
@pytest.mark.parametrize("b", ["cup_morning", "cup_today", "rinse_morning", "rinse_today"])
def test_real_waves_of_different_kinds_do_not_match(a, b):
    assert curve_distance(REAL[a], REAL[b]) > MAX_CURVE_DISTANCE
    assert curve_distance(REAL[b], REAL[a]) > MAX_CURVE_DISTANCE


@pytest.mark.parametrize("a", ["cup_morning", "cup_today"])
@pytest.mark.parametrize("b", ["rinse_morning", "rinse_today"])
def test_real_cups_and_rinses_do_not_match(a, b):
    assert curve_distance(REAL[a], REAL[b]) > MAX_CURVE_DISTANCE


def test_export_import_keeps_curves():
    p = Profile("Cup", True, [{"peak_w": 1300.0, "curve": [[0.0, 600.0], [0.5, 1300.0]]}])
    assert import_profile_data(export_profile(p)) == p


@pytest.mark.parametrize(
    "bad",
    [
        [[0, 1]],
        [[0, 1], [1]],
        [[1, 5], [0, 5]],
        "x",
        [[0, True], [1, 2]],
        [[0, math.nan], [1, 2]],
        [[0, 1], [math.inf, 2]],
    ],
)
def test_import_rejects_bad_curves(bad):
    data = {"format": EXPORT_FORMAT, "version": 1, "name": "x", "examples": [{"peak_w": 1, "curve": bad}]}
    with pytest.raises(ValueError, match="curve"):
        import_profile_data(data)


# ---- doubles and early naming ----------------------------------------------


def _double(c):
    """A double cup made from a real cup: its brewing stretch (18.1-39.7 s) twice."""
    pre = [p for p in c if p[0] < 18.1]
    brew = [p for p in c if 18.1 <= p[0] <= 39.7]
    post = [p for p in c if p[0] > 39.7]
    shift = brew[-1][0] - brew[0][0] + 0.5
    return pre + brew + [[round(t + shift, 1), w] for t, w in brew] + [[round(t + shift, 1), w] for t, w in post]


def _profiles(double=False):
    found = {
        "Power up": Profile("Power up", False, [{"peak_w": 1798.0, "curve": REAL["power_up_warm"]}]),
        "Cup": Profile("Cup", True, [{"peak_w": 1353.0, "curve": REAL["cup_morning"]}]),
        "Rinsing off": Profile("Rinsing off", False, [{"peak_w": 48.0, "curve": REAL["rinse_morning"]}]),
    }
    if double:
        found["Double cup"] = Profile(
            "Double cup", True, [{"peak_w": 1358.0, "curve": _double(REAL["cup_morning"])}], counters={"Cup": 2}
        )
    return found


def _final(curve, profiles):
    wave = Wave(id="x", started=0, ended=0, curve=curve, features={"peak_w": max(w for _, w in curve)})
    match(wave, profiles)
    return wave.profile


def test_a_double_is_never_counted_as_one_cup():
    assert _final(_double(REAL["cup_today"]), _profiles()) is None


def test_double_and_single_cups_each_find_their_profile():
    assert _final(_double(REAL["cup_today"]), _profiles(double=True)) == "Double cup"
    assert _final(REAL["cup_today"], _profiles(double=True)) == "Cup"


def test_a_cup_is_named_halfway_through():
    cup = REAL["cup_today"]
    named = [t for i, (t, _) in enumerate(cup) if sure_profile(cup[: i + 1], _profiles()) == "Cup"]
    assert named and named[0] < 0.6 * cup[-1][0]


def test_a_cup_that_may_become_a_double_is_not_named_early():
    cup = REAL["cup_today"]
    assert all(sure_profile(cup[: i + 1], _profiles(double=True)) is None for i in range(len(cup)))


def test_a_double_is_named_once_longer_than_any_cup():
    double = _double(REAL["cup_today"])
    named = [t for i, (t, _) in enumerate(double) if sure_profile(double[: i + 1], _profiles(double=True))]
    assert named and sure_profile(double, _profiles(double=True)) == "Double cup"
    assert named[0] > REAL["cup_morning"][-1][0]


def test_export_import_keeps_counter_and_count():
    p = Profile("Double cup", True, [{"peak_w": 1300.0}], counters={"Cup": 2})
    assert import_profile_data(export_profile(p)) == p


@pytest.mark.parametrize(("key", "value"), [("count", 0), ("count", 1.5), ("count", True), ("counter", " ")])
def test_import_rejects_bad_counter_settings(key, value):
    data = {"format": EXPORT_FORMAT, "version": 1, "name": "x", "examples": [{"peak_w": 1}], key: value}
    with pytest.raises(ValueError, match=key):
        import_profile_data(data)


# ---- drink on its way ------------------------------------------------------


def _verdicts(curve, profiles):
    return [drink_on_its_way(curve[: i + 1], profiles) for i in range(len(curve))]


def test_a_cup_is_a_drink_before_the_profile_is_known():
    profiles = _profiles(double=True)  # cup or double cup: not named early, but a drink either way
    cup = REAL["cup_today"]
    verdicts = _verdicts(cup, profiles)
    first = verdicts.index(True)
    assert cup[first][0] < 0.6 * cup[-1][0]
    assert all(sure_profile(cup[: i + 1], profiles) is None for i in range(len(cup)))


def test_power_up_and_rinse_are_never_a_drink():
    profiles = _profiles(double=True)
    for name in ("power_up_cold", "power_up_warm", "rinse_today"):
        assert True not in _verdicts(REAL[name], profiles), name


def test_nothing_known_yet_is_none():
    assert drink_on_its_way([[0, 600.0], [0.5, 600.0]], {}) is None


# ---- two actions close together in one wave -------------------------------------


def _all_profiles():
    return {
        "Power up": Profile(
            "Power up",
            False,
            [{"peak_w": 1798.0, "curve": REAL["power_up_warm"]}, {"peak_w": 1814.0, "curve": REAL["power_up_cold"]}],
        ),
        "Cup": Profile(
            "Cup",
            True,
            [{"peak_w": 1353.0, "curve": REAL["cup_morning"]}, {"peak_w": 1358.0, "curve": REAL["cup_today"]}],
        ),
        "Rinsing off": Profile("Rinsing off", False, [{"peak_w": 48.0, "curve": REAL["rinse_morning"]}]),
        "Espresso": Profile("Espresso", True, [{"peak_w": 1309.0, "curve": REAL["espresso"]}]),
        "Double espresso": Profile(
            "Double espresso", True, [{"peak_w": 1297.0, "curve": REAL["double_espresso"]}], counters={"Espresso": 2}
        ),
    }


def _real_wave(name):
    curve = REAL[name]
    return Wave(
        id=name,
        started=1_000_000.0,
        ended=1_000_000.0 + curve[-1][0],
        curve=curve,
        features=wave_features([(t, w) for t, w in curve], 300.0, START_W),
    )


def test_idle_gaps_and_cut():
    c = [[0, 600.0], [1, 600.0], [2, 2.0], [14, 2.0], [15, 1200.0], [16, 1200.0], [17, 2.0]]
    assert idle_gaps(c, 10.0) == [(2, 15)]
    assert cut(c, 15, 99, 10.0) == (15, [[0, 1200.0], [1, 1200.0]])


def test_a_power_up_and_a_cup_in_one_wave_are_split():
    wave = _real_wave("power_up_then_cup")
    profiles = _all_profiles()
    match(wave, profiles)
    assert wave.profile is None
    parts = split_match(wave, profiles, START_W)
    assert [p.profile for p in parts] == ["Power up", "Cup"]
    assert parts[1].started > parts[0].ended
    assert all(p.source == "split" for p in parts)


@pytest.mark.parametrize("name", ["power_up_cold", "power_up_warm", "cup_today", "espresso", "double_espresso"])
def test_single_actions_match_whole(name):
    wave = _real_wave(name)
    match(wave, _all_profiles())
    assert wave.profile is not None


def test_a_cup_after_a_power_up_is_never_guessed_as_a_double_espresso():
    c, profiles = REAL["power_up_then_cup"], _all_profiles()
    named = {sure_profile(current_part(c[: i + 1], profiles, START_W), profiles) for i in range(len(c))}
    assert "Double espresso" not in named


def test_the_power_ups_own_pause_does_not_cut_it():
    c, profiles = REAL["power_up_warm"], _all_profiles()
    assert current_part(c, profiles, START_W) == c


# ---- brewing and counters --------------------------------------------------------


def test_stored_profiles_from_older_versions_are_converted():
    old = {"drink": True, "examples": [], "counter": "Espresso", "count": 2}
    p = profile_from_stored("Double espresso", old)
    assert (p.brewing, p.counters, p.amounts) == (True, {"Espresso": 2}, {"Espresso": 2})
    plain = profile_from_stored("Cup", {"drink": True, "examples": []})
    assert (plain.counters, plain.amounts) == ({}, {"Cup": 1})


def test_export_import_with_several_counters():
    p = Profile("Power up + cup", True, [{"peak_w": 1800.0}], counters={"Power up": 1, "Cup": 1})
    data = export_profile(p)
    assert data["version"] == 2 and data["counters"] == {"Power up": 1, "Cup": 1} and data["brewing"] is True
    assert import_profile_data(data) == p


def test_a_version_1_file_still_imports():
    old = {"format": EXPORT_FORMAT, "version": 1, "name": "Double espresso", "drink": True}
    old |= {"counter": "Espresso", "count": 2, "examples": [{"peak_w": 1300}]}
    p = import_profile_data(old)
    assert (p.brewing, p.amounts) == (True, {"Espresso": 2})


@pytest.mark.parametrize("bad", [{}, {"Cup": 0}, {"Cup": 1.5}, {"Cup": True}, {" ": 1}, ["Cup"]])
def test_import_rejects_bad_counters(bad):
    data = {"format": EXPORT_FORMAT, "version": 2, "name": "x", "brewing": True, "examples": [{"peak_w": 1}]}
    with pytest.raises(ValueError, match="counter"):
        import_profile_data(data | {"counters": bad})


def test_drink_counters_are_the_ones_a_brewing_profile_adds_to_alone():
    profiles = {
        "Power up": Profile("Power up", False),
        "Cup": Profile("Cup", True),
        "Power up + cup": Profile("Power up + cup", True, counters={"Power up": 1, "Cup": 1}),
        "Double espresso": Profile("Double espresso", True, counters={"Espresso": 2}),
    }
    assert drink_counters(profiles) == {"Cup", "Espresso"}


def test_profiles_stored_by_this_version_load_back():
    for p in (Profile("Cup", True), Profile("Power up + cup", True, counters={"Power up": 1, "Cup": 1})):
        assert profile_from_stored(p.name, p.as_dict()) == p


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_import_rejects_numbers_that_storage_cannot_keep(value):
    base = {"format": EXPORT_FORMAT, "version": 1, "name": "x"}
    with pytest.raises(ValueError, match="NaN or Infinity"):
        import_profile_data({**base, "examples": [{"peak_w": value}]})
    with pytest.raises(ValueError, match="NaN or Infinity"):
        import_profile_data({**base, "examples": [{"peak_w": 1, "energy_wh": value}]})
    with pytest.raises(ValueError, match="settle_s"):
        import_profile_data({**base, "examples": [{"peak_w": 1}], "settle_s": value})


def test_stored_examples_damaged_by_an_old_import_are_dropped_when_loading():
    good = {"peak_w": 900.0, "curve": [[0.0, 10.0], [1.0, 900.0]]}
    stored = {
        "brewing": True,
        "examples": [good, {"peak_w": None}, {"peak_w": 5.0, "curve": [[0.0, None], [1.0, 2.0]]}, "x", {"curve": []}],
    }
    assert profile_from_stored("Cup", stored).examples == [good]

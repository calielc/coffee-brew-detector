"""Water filter counting (water_filter.py has no Home Assistant imports)."""

from __future__ import annotations

import pytest
from water_filter import DAY_S, WaterFilter

T0 = 1_000_000.0


def test_counts_up_without_a_limit():
    f = WaterFilter()
    f.add(1)
    f.add(2)  # a double espresso
    assert f.used == 3
    assert f.remaining is None
    assert not f.due(T0)


def test_drink_limit():
    f = WaterFilter(limit=3)
    f.add(2)
    assert f.remaining == 1 and not f.due(T0)
    f.add(2)
    assert f.remaining == 0 and f.due(T0)


def test_day_limit():
    f = WaterFilter(max_days=60)
    f.reset(T0)
    assert not f.due(T0 + 59 * DAY_S)
    assert f.due(T0 + 60 * DAY_S)
    assert f.days(T0 + 1.5 * DAY_S) == pytest.approx(1.5)


def test_no_day_limit_before_the_first_reset():
    assert WaterFilter(max_days=1).days(T0) is None
    assert not WaterFilter(max_days=1).due(T0)


def test_reset_keeps_the_previous_total():
    f = WaterFilter()
    f.add(5)
    f.reset(T0)
    assert (f.used, f.previous_used, f.replaced) == (0, 5, T0)
    f.add(7)
    f.reset(T0 + DAY_S)
    assert f.previous_used == 7


def test_round_trip_and_unknown_keys():
    f = WaterFilter(used=4, limit=50, max_days=60, replaced=T0, previous_used=40)
    assert WaterFilter.from_dict({**f.as_dict(), "future_key": 1}) == f
    assert WaterFilter.from_dict(None) == WaterFilter()

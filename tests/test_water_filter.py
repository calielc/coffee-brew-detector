"""Water filter expiry (water_filter.py has no Home Assistant imports)."""

from __future__ import annotations

from datetime import date

from water_filter import DEFAULT_LIFETIME_DAYS, WaterFilter


def test_nothing_expires_before_the_first_reset():
    f = WaterFilter()
    assert f.expires is None
    assert not f.expired(date(2030, 1, 1))


def test_expires_after_the_lifetime():
    f = WaterFilter(replaced=date(2026, 10, 2), lifetime_days=60)
    assert f.expires == date(2026, 12, 1)
    assert not f.expired(date(2026, 11, 30))
    assert f.expired(date(2026, 12, 1))


def test_default_lifetime_is_two_months():
    assert DEFAULT_LIFETIME_DAYS == 60
    assert WaterFilter(replaced=date(2026, 1, 1)).expires == date(2026, 3, 2)


def test_round_trip_and_old_or_unknown_keys():
    f = WaterFilter(replaced=date(2026, 10, 2), lifetime_days=90)
    assert WaterFilter.from_dict({**f.as_dict(), "used": 4, "future_key": 1}) == f
    assert WaterFilter.from_dict(None) == WaterFilter()

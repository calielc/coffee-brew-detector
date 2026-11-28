"""Maintenance tasks (maintenance.py has no Home Assistant imports)."""

from __future__ import annotations

from datetime import date

from maintenance import TASKS, Task, load_tasks


def test_defaults():
    assert TASKS == {"filter": 60, "descale": 90}
    tasks = load_tasks(None)
    assert tasks["filter"] == Task(interval_days=60)
    assert tasks["descale"] == Task(interval_days=90)


def test_nothing_is_due_before_it_was_ever_done():
    task = Task(interval_days=60)
    assert task.due is None
    assert not task.overdue(date(2030, 1, 1))


def test_due_and_overdue():
    task = Task(interval_days=60, last_done=date(2026, 10, 2))
    assert task.due == date(2026, 12, 1)
    assert not task.overdue(date(2026, 11, 30))
    assert task.overdue(date(2026, 12, 1))


def test_round_trip_and_unknown_keys():
    tasks = {"filter": Task(60, date(2026, 10, 2)), "descale": Task(120, None)}
    stored = {name: t.as_dict() for name, t in tasks.items()}
    stored["filter"]["future_key"] = 1
    assert load_tasks(stored) == tasks

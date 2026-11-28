"""Maintenance tasks done every N days (water filter, descaling). Pure Python, no Home Assistant imports."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

# task -> default interval in days. Philips/Saeco: replace the Intenza+ filter every 2 months,
# descale about every 3 months.
TASKS = {"filter": 60, "descale": 90}


@dataclass
class Task:
    """The day a task was last done and how many days until it is due again."""

    interval_days: int
    last_done: date | None = None  # None until it is first marked done

    @property
    def due(self) -> date | None:
        """The day the task is due, or None before it was ever marked done."""
        return None if self.last_done is None else self.last_done + timedelta(days=self.interval_days)

    def overdue(self, today: date) -> bool:
        """True from the due day on."""
        return self.due is not None and today >= self.due

    def as_dict(self) -> dict:
        return {
            "last_done": None if self.last_done is None else self.last_done.isoformat(),
            "interval_days": self.interval_days,
        }

    @classmethod
    def from_dict(cls, data: dict | None, default_interval: int) -> Task:
        data = data or {}
        last = data.get("last_done")
        return cls(
            interval_days=int(data.get("interval_days", default_interval)),
            last_done=date.fromisoformat(last) if isinstance(last, str) else None,
        )


def load_tasks(data: dict | None) -> dict[str, Task]:
    """All tasks from stored data, with defaults for tasks not stored yet."""
    data = data or {}
    return {name: Task.from_dict(data.get(name), interval) for name, interval in TASKS.items()}

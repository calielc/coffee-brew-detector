"""Water filter expiry: replaced date plus a lifetime in days. Pure Python, no Home Assistant imports."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

DEFAULT_LIFETIME_DAYS = 60  # e.g. Philips/Saeco Intenza+ CA6702: replace every 2 months


@dataclass
class WaterFilter:
    """The day the filter went in and how many days it lasts."""

    replaced: date | None = None  # None until the first reset
    lifetime_days: int = DEFAULT_LIFETIME_DAYS

    @property
    def expires(self) -> date | None:
        """The day the filter expires, or None before the first reset."""
        return None if self.replaced is None else self.replaced + timedelta(days=self.lifetime_days)

    def expired(self, today: date) -> bool:
        """True from the expiry day on."""
        return self.expires is not None and today >= self.expires

    def as_dict(self) -> dict:
        return {
            "replaced": None if self.replaced is None else self.replaced.isoformat(),
            "lifetime_days": self.lifetime_days,
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> WaterFilter:
        data = data or {}
        replaced = data.get("replaced")
        return cls(
            replaced=date.fromisoformat(replaced) if isinstance(replaced, str) else None,
            lifetime_days=int(data.get("lifetime_days", DEFAULT_LIFETIME_DAYS)),
        )

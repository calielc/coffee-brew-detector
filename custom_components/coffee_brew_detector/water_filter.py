"""Water filter use, counted in drinks. Pure Python, no Home Assistant imports."""

from __future__ import annotations

from dataclasses import asdict, dataclass

DAY_S = 86400.0


@dataclass
class WaterFilter:
    """Drinks made since the filter was put in, and optional limits.

    A limit of 0 means no limit, so the filter can be tracked before its real
    capacity is known; previous_used keeps the last filter's total to learn it.
    """

    used: int = 0
    limit: int = 0  # drinks per filter, 0 = no limit
    max_days: int = 0  # days per filter, 0 = no limit
    replaced: float | None = None  # unix seconds of the last reset
    previous_used: int | None = None  # drinks the previous filter lasted

    def add(self, drinks: int) -> None:
        self.used += drinks

    def reset(self, when: float) -> None:
        """A new filter went in at `when`."""
        if self.replaced is not None or self.used:
            self.previous_used = self.used
        self.used = 0
        self.replaced = when

    @property
    def remaining(self) -> int | None:
        """Drinks left before the limit, or None without a limit."""
        return max(0, self.limit - self.used) if self.limit else None

    def days(self, now: float) -> float | None:
        """Days since the last reset, or None before the first reset."""
        return None if self.replaced is None else max(0.0, (now - self.replaced) / DAY_S)

    def due(self, now: float) -> bool:
        """True when a limit is reached: drinks, or days since the reset."""
        if self.limit and self.used >= self.limit:
            return True
        days = self.days(now)
        return bool(self.max_days and days is not None and days >= self.max_days)

    def as_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> WaterFilter:
        return cls(**{k: v for k, v in (data or {}).items() if k in cls.__dataclass_fields__})

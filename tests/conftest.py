"""Shared test helpers."""

from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))  # custom_components.coffee_brew_detector (needs Home Assistant)
sys.path.insert(0, str(ROOT / "custom_components" / "coffee_brew_detector"))  # detector alone

STEP_S = 0.5


def curve(*segments: tuple[float, float], start: float = 1_000_000.0) -> list[tuple[float, float]]:
    """Samples every 0.5 s from (seconds, watts) segments, like a polled plug."""
    samples, t = [], start
    for seconds, watts in segments:
        for _ in range(round(seconds / STEP_S)):
            samples.append((t, watts))
            t += STEP_S
    return samples

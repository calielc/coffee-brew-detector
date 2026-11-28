"""Release version rules (.github/scripts/next_version.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "next_version", Path(__file__).parent.parent / ".github" / "scripts" / "next_version.py"
)
nv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(nv)


@pytest.mark.parametrize(
    ("messages", "bump"),
    [
        (["fix: keep tail in wave"], "patch"),
        (["docs: readme", "ci: release"], "patch"),
        (["feat: export profiles"], "minor"),
        (["fix: a", "feat(engine): b"], "minor"),
        (["feat!: drop start_recording"], "major"),
        (["refactor!: remove label_wave"], "major"),
        (["feat: x\n\nBREAKING CHANGE: services renamed"], "major"),
        (["Merge branch 'x'"], "patch"),
        ([], "patch"),
    ],
)
def test_bump_for(messages, bump):
    assert nv.bump_for(messages) == bump


@pytest.mark.parametrize(
    ("previous", "bump", "version"),
    [
        ("v0.2.0", "patch", "0.2.1"),
        ("v0.2.3", "minor", "0.3.0"),
        ("v0.2.3", "major", "1.0.0"),
        (None, "patch", "0.0.1"),
        (None, "minor", "0.1.0"),
    ],
)
def test_next_version(previous, bump, version):
    assert nv.next_version(previous, bump) == version


@pytest.mark.parametrize(
    ("title", "ok"),
    [
        ("feat: add export", True),
        ("fix(detector): keep tail", True),
        ("feat!: remove label_wave", True),
        ("Add export", False),
        ("feat:missing space", False),
        ("feat: ", False),
        ("FEAT: shouting", False),
    ],
)
def test_is_title(title, ok):
    assert nv.is_title(title) is ok

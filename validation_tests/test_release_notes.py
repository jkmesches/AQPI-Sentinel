"""The release notes on the /changelog page agree with the release.

Run with:

    python -m pytest validation_tests/test_release_notes.py
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
RELEASE = re.compile(r"version: '([\d.]+)',\s*date: '([\d-]+)'")


def noted() -> list[tuple[str, str]]:
    """Return the version and date of each release on the page, in its order."""
    return RELEASE.findall((ROOT / "frontend/src/lib/releases.ts").read_text())


def test_the_newest_note_is_the_version_being_built() -> None:
    """The footer's version number opens the page, so its own notes must be there."""
    source = (ROOT / "backend/_version.py").read_text()
    version = re.search(r'^__version__ = "([^"]+)"', source, re.MULTILINE)
    assert version is not None
    assert noted()[0][0] == version.group(1)


@pytest.mark.parametrize(("version", "date"), noted())
def test_each_note_has_the_changelogs_date(version: str, date: str) -> None:
    """Both name the same release, on the same day."""
    assert f"\n## [{version}] - {date}\n" in (ROOT / "CHANGELOG.md").read_text()


def test_the_notes_are_newest_first() -> None:
    """The page shows them in the order of the file."""
    versions = [tuple(map(int, v.split("."))) for v, _ in noted()]
    assert versions == sorted(versions, reverse=True)

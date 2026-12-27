"""Counting one UTC day's composite files by name, and wording the result.

A composite is written on a fixed cadence with its nominal time in its name, so a finished
day's folder shows which times have no file. Only names are read. A file that was cut short
while being copied therefore counts as present.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

DAY_S = 86_400

NOT_COUNTED = "not counted yet"


@dataclass(frozen=True)
class FileSet:
    """One composite whose files are counted.

    Attributes:
        key: The id it is stored under.
        label: What the report calls it.
        folder: Its folder, which holds one YYYY/MM/DD folder per UTC day.
    """

    key: str
    label: str
    folder: Path


@dataclass(frozen=True)
class NameRule:
    """How a composite's files are named and how often one is due.

    Attributes:
        pattern: Matches a file name, with YYYYMMDD and HHMMSS (UTC) as groups 1 and 2.
        cadence_s: Seconds between files, a divisor of one day.

    Raises:
        ValueError: For a cadence that does not divide the day.
    """

    pattern: re.Pattern[str]
    cadence_s: int

    def __post_init__(self) -> None:
        if self.cadence_s <= 0 or DAY_S % self.cadence_s:
            raise ValueError(f"cadence_s must divide {DAY_S}, got {self.cadence_s}")


@dataclass(frozen=True)
class DayCount:
    """The count for one composite and day.

    Attributes:
        expected: How many files the day should have.
        missing: The nominal times with no file, in order. Empty when the count is unknown.
        reason: Why the count is unknown, or None when the files were counted.
    """

    expected: int
    missing: tuple[datetime, ...]
    reason: str | None = None

    @property
    def present(self) -> int | None:
        """How many of the expected files exist, None when the count is unknown."""
        return None if self.reason is not None else self.expected - len(self.missing)


class UnrecognizedNamesError(ValueError):
    """The folder has entries, and none is named for a time that day."""


def day_folder(folder: Path, day: date) -> Path:
    """Return the folder holding `day`'s files."""
    return folder / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}"


def list_names(folder: Path, limit: int) -> list[str]:
    """List the names in `folder`. Blocks, for as long as the storage takes to answer.

    Args:
        folder: The folder to list.
        limit: The most entries to read.

    Returns:
        The names, unordered.

    Raises:
        OSError: If the folder cannot be read, or holds more than `limit` entries.
    """
    names: list[str] = []
    with os.scandir(folder) as entries:
        for entry in entries:
            if len(names) >= limit:
                raise OSError(f"more than {limit} entries in {folder}")
            names.append(entry.name)
    return names


def count_names(names: Iterable[str], day: date, rule: NameRule) -> DayCount:
    """Compare the file names in a day's folder with the times that should have one.

    Args:
        names: The names in the folder.
        day: The UTC day.
        rule: How the files are named and how often one is due.

    Returns:
        The count. Names that match no expected time are ignored.

    Raises:
        UnrecognizedNamesError: If there are names and none matches an expected time, since a
            change of naming would otherwise read as a day with every file missing.
    """
    start = datetime.combine(day, time(), UTC)
    step = timedelta(seconds=rule.cadence_s)
    expected = [start + i * step for i in range(DAY_S // rule.cadence_s)]
    listed = list(names)
    found = {_name_time(name, rule.pattern) for name in listed}
    missing = tuple(t for t in expected if t not in found)
    if listed and len(missing) == len(expected):
        raise UnrecognizedNamesError(f"none of {len(listed)} names is a time on {day}")
    return DayCount(len(expected), missing)


def _name_time(name: str, pattern: re.Pattern[str]) -> datetime | None:
    match = pattern.match(name)
    if match is None:
        return None
    try:
        return datetime.strptime(match[1] + match[2], "%Y%m%d%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return None


def longest_gap(missing: Sequence[datetime], cadence_s: int) -> tuple[datetime, datetime] | None:
    """Find the longest run of consecutive missing files, the earliest when runs tie.

    Args:
        missing: The missing times, in order.
        cadence_s: Seconds between files.

    Returns:
        The first and last missing time of the run, or None when nothing is missing.
    """
    best: tuple[datetime, datetime] | None = None
    first = previous = None
    for t in missing:
        if first is None or previous is None or (t - previous).total_seconds() != cadence_s:
            first = t
        previous = t
        if best is None or t - first > best[1] - best[0]:
            best = (first, t)
    return best


def describe(count: DayCount, cadence_s: int) -> str:
    """Word a count for the report.

    Args:
        count: The count.
        cadence_s: Seconds between files.

    Returns:
        For example "701 of 720, 19 missing, longest gap 07:18 to 07:22".
    """
    if count.reason is not None:
        return f"count unknown, {count.reason}"
    head = f"{count.present} of {count.expected}"
    gap = longest_gap(count.missing, cadence_s)
    if gap is None:
        return f"{head}, none missing"
    if len(count.missing) == 1:
        return f"{head}, 1 missing at {gap[0]:%H:%M}"
    if gap[0] == gap[1]:
        return f"{head}, {len(count.missing)} missing, no two in a row"
    return f"{head}, {len(count.missing)} missing, longest gap {gap[0]:%H:%M} to {gap[1]:%H:%M}"

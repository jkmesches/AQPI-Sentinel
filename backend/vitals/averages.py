"""Combining rows: the 10-minute averages, and the points of a plot.

A reading is a pair (mean and maximum), a single number (the last value), or a single number whose
name ends in `_total` (a sum over the minute). Averages weight each row by its samples, maxima
stay maxima, and totals add up.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import cast

from .message import (
    BLOCKED_GROUP,
    MAX_LIST,
    MAX_NUMBER,
    MAX_READINGS,
    Path,
    is_number,
    is_pair,
    leaves,
)

BUCKET = timedelta(minutes=10)
# The most readings one plot draws. Rows can each bring new names, and without a bound the plot
# of a day of them would not fit in memory.
MAX_SERIES = MAX_READINGS
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# The largest count of a blocked process in a period says more than its average.
_PEAK_GROUP = BLOCKED_GROUP


@dataclass(frozen=True)
class Sample:
    """One stored row, of a minute or of 10 minutes.

    Attributes:
        t: The start of its period, UTC.
        n: The samples it holds.
        minutes: The minutes it holds, 1 for a one-minute row.
        boot_id: Which boot it belongs to, or None.
        data: The readings by group.
    """

    t: datetime
    n: int
    minutes: int
    boot_id: str | None
    data: Mapping[str, object]


@dataclass(slots=True)
class Tally:
    """A running average, maximum, and sum of one reading."""

    weight: float = 0.0
    weighted: float = 0.0
    peak: float = float("-inf")
    total: float = 0.0
    minutes: int = 0

    def add(self, value: object, sample: Sample) -> None:
        """Count one row's reading.

        Args:
            value: A number, or a pair of a mean and a maximum.
            sample: The row it came from.
        """
        mean, peak = cast("list[float]", value) if isinstance(value, list) else (value, value)
        mean, peak = float(cast("float", mean)), float(cast("float", peak))
        self.weight += sample.n
        self.weighted += mean * sample.n
        self.peak = max(self.peak, peak)
        self.total += mean
        self.minutes += sample.minutes

    @property
    def mean(self) -> float:
        """The average over the samples counted so far."""
        return self.weighted / self.weight


@dataclass
class Series:
    """One reading over time, one value per point and None where there is none.

    Attributes:
        path: Its group, then its names, e.g. ("disks", "sda", "read_ms").
        mean: The averages, or the amount per minute for a total.
        peak: The maxima, or all None for a total.
    """

    path: Path
    mean: list[float | None] = field(default_factory=list)
    peak: list[float | None] = field(default_factory=list)


def bucket_of(t: datetime) -> datetime:
    """Return the start of the 10 minutes that a time falls in."""
    return t - (t - _EPOCH) % BUCKET


def is_total(path: Path) -> bool:
    """Say whether a reading is a sum over its period."""
    return path[-1].endswith("_total")


def average(samples: Sequence[Sample]) -> dict[str, object]:
    """Combine rows into one.

    A last value becomes a pair, so its largest value in the period is kept. A reading missing
    from some of the rows is averaged over the ones that have it. Of more than MAX_READINGS
    readings, the ones in the most rows are kept.

    Args:
        samples: The rows in time order.

    Returns:
        The combined readings, in the shape of a row's.
    """
    found: dict[Path, list[tuple[Sample, object]]] = {}
    for sample in samples:
        for path, value in leaves(sample.data):
            found.setdefault(path, []).append((sample, value))
    if len(found) > MAX_READINGS:
        commonest = sorted(found, key=lambda path: (-len(found[path]), path))
        found = {path: found[path] for path in commonest[:MAX_READINGS]}
    combined: dict[str, object] = {}
    for path, values in found.items():
        _put(combined, path, _combine(path, values))
    names = combined.get(_PEAK_GROUP)
    if isinstance(names, dict):
        combined[_PEAK_GROUP] = _most_blocked(names)
    return combined


def without_readings(sample: Sample) -> Sample:
    """Copy a row with nothing but its most blocked processes, to hold many rows at once."""
    names = sample.data.get(_PEAK_GROUP)
    kept = _most_blocked(names) if isinstance(names, dict) else {}
    return replace(sample, data={_PEAK_GROUP: kept})


def points(samples: Iterable[Sample], start: datetime, step: timedelta, count: int) -> list[Series]:
    """Spread the numeric readings over evenly spaced points.

    Args:
        samples: The rows, in any order, read once. Those outside the points are left out, and so
            is a reading that first appears after MAX_SERIES others.
        start: The start of the first point.
        step: The time between points, above 0.
        count: How many points, at least 1.

    Returns:
        One series per reading, sorted by path, each `count` long.
    """
    tallies: dict[Path, dict[int, Tally]] = {}
    for sample in samples:
        place = (sample.t - start) // step
        if not 0 <= place < count:
            continue
        for path, value in leaves(sample.data):
            if path not in tallies and len(tallies) >= MAX_SERIES:
                continue
            if path[0] != _PEAK_GROUP and (is_number(value) or is_pair(value)):
                tallies.setdefault(path, {}).setdefault(place, Tally()).add(value, sample)
    return [_series(path, tallies[path], count) for path in sorted(tallies)]


def blocked_peaks(samples: Sequence[Sample]) -> list[tuple[str, float, datetime]]:
    """List the blocked processes, worst first.

    Args:
        samples: The rows, in any order.

    Returns:
        Each process name with its largest count and the time of the row that had it.
    """
    worst: dict[str, tuple[float, datetime]] = {}
    for sample in samples:
        names = sample.data.get(_PEAK_GROUP)
        if not isinstance(names, dict):
            continue
        for name, count in names.items():
            if is_number(count) and (name not in worst or count > worst[name][0]):
                worst[name] = (float(count), sample.t)
    ranked = [(name, count, t) for name, (count, t) in worst.items()]
    return sorted(ranked, key=_by_peak)


def boots(samples: Sequence[Sample]) -> list[datetime]:
    """List the restarts.

    Args:
        samples: The rows in time order.

    Returns:
        The time of each row whose boot id differs from the one before it.
    """
    changes = []
    known: str | None = None
    for sample in samples:
        if sample.boot_id is None:
            continue
        if known is not None and sample.boot_id != known:
            changes.append(sample.t)
        known = sample.boot_id
    return changes


def _combine(path: Path, values: Sequence[tuple[Sample, object]]) -> object:
    """Combine one reading's values, following the kind of the newest one."""
    newest = values[-1][1]
    if is_number(newest) or is_pair(newest):
        tally = Tally()
        for sample, value in values:
            if is_number(value) or is_pair(value):
                tally.add(value, sample)
        if path[0] == _PEAK_GROUP:
            return tally.peak
        if is_total(path):
            # A stored number past the limit would be left out of the plots.
            return _short(max(-MAX_NUMBER, min(MAX_NUMBER, tally.total)))
        return [_short(tally.mean), _short(tally.peak)]
    if isinstance(newest, list):
        listed = {v for _, value in values if isinstance(value, list) for v in value}
        return sorted(str(v) for v in listed)[:MAX_LIST]
    return newest


def _put(target: dict[str, object], path: Path, value: object) -> None:
    """Set a reading in nested groups, leaving out one whose group is itself a reading."""
    group = target
    for key in path[:-1]:
        inner = group.setdefault(key, {})
        if not isinstance(inner, dict):
            return
        group = inner
    _ = group.setdefault(path[-1], value)


def _series(path: Path, tallies: Mapping[int, Tally], count: int) -> Series:
    series = Series(path, [None] * count, [None] * count)
    for place, tally in tallies.items():
        if is_total(path):
            series.mean[place] = _short(tally.total / tally.minutes)
        else:
            series.mean[place] = _short(tally.mean)
            series.peak[place] = _short(tally.peak)
    return series


def _short(value: float) -> float:
    """Round to 9 significant digits, which keeps byte counts whole up to a gigabyte."""
    return float(f"{value:.9g}")


def _most_blocked(names: Mapping[str, object]) -> dict[str, object]:
    counts = [(name, count) for name, count in names.items() if is_number(count)]
    return dict(sorted(counts, key=_by_count)[:MAX_LIST])


def _by_count(item: tuple[str, object]) -> tuple[float, str]:
    return -float(cast("float", item[1])), item[0]


def _by_peak(item: tuple[str, float, datetime]) -> tuple[float, str]:
    return -item[1], item[0]

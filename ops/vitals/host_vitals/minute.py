"""Collect the samples of one minute and turn them into the row that Sentinel stores."""

import json
import math
import time
from collections import deque
from copy import copy
from typing import Any, Deque, Dict, List, Tuple, Union

from host_vitals.counters import Reading, Sample

Row = Dict[str, Any]
Summary = Union[float, List[float]]

MINUTE_S = 60
MAX_ITEMS = 16
MAX_NAMES = 10
# Sentinel refuses more samples in a minute, which only a clock that keeps moving back can give.
MAX_SAMPLES = 60
# Sentinel refuses a row over 16,384 characters, counted without these three.
MAX_ROW_CHARS = 16000
UNCOUNTED = frozenset({"t", "n", "boot_id"})
# These hardly change within a minute, so their last value says enough.
LAST_ONLY = frozenset({"cores", "mem_total_mb", "uptime_s", "tasks"})
# When a server has more devices than fit in a row, the ones with the most of these are kept. A
# stalled mount does no operations, so its waiting requests come first.
BUSIEST_BY = {
    "disks": ("busy_pct", "queue"),
    "nfs": ("waiting", "ops_s"),
    "network": ("errors_total", "rx_mb_s"),
}


def minute_of(now: float) -> int:
    """Return the start of the minute that holds a time, both in seconds since 1970."""
    return int(now // MINUTE_S) * MINUTE_S


def iso(when: float) -> str:
    """Write a time as Sentinel expects it (e.g., 2026-12-31T01:00:00Z)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))


def _summary(name: str, seen: List[float]) -> Summary:
    """Reduce a minute's values to a sum, the last value, or the mean and the maximum."""
    if name.endswith("_total"):
        return round(math.fsum(seen), 2)
    if name in LAST_ONLY:
        return round(seen[-1], 2)
    return [round(math.fsum(seen) / len(seen), 2), round(max(seen), 2)]


def _peak(summary: Dict[str, Summary], name: str) -> float:
    """Return the highest value of one measurement, or 0 if the device doesn't have it."""
    value = summary.get(name, 0.0)
    return value[-1] if isinstance(value, list) else value


def _busiest(
    summaries: Dict[str, Dict[str, Summary]], names: Tuple[str, ...]
) -> Dict[str, Dict[str, Summary]]:
    """Keep the devices with the highest values of these measurements, the first one first."""

    def rank(item: str) -> List[float]:
        return [-_peak(summaries[item], name) for name in names]

    return {item: summaries[item] for item in sorted(summaries, key=rank)[:MAX_ITEMS]}


def _drop_one(row: Row) -> bool:
    """Take the least telling item out of a row, or tell that nothing more can go.

    The groups are in order from the busiest item to the least busy. Filesystems and mounts with
    waiting requests stay longest, and one item of each group always stays.
    """
    calm = [name for name, seen in row.get("nfs", {}).items() if not _peak(seen, "waiting")]
    for group in ("network", "disks"):
        if len(row.get(group, {})) > 1:
            _ = row[group].popitem()
            return True
    if calm and len(row["nfs"]) > 1:
        del row["nfs"][calm[-1]]
        return True
    for group in ("blocked_names", "nfs", "filesystems"):
        if len(row.get(group, {})) > 1:
            _ = row[group].popitem()
            return True
    if len(row.get("failed_units", [])) > 1:
        _ = row["failed_units"].pop()
        return True
    return False


def fit(row: Row) -> Row:
    """Make a row small enough for Sentinel, which would otherwise refuse it.

    Args:
        row: The row. It isn't changed.

    Returns:
        The row, without its least busy items if it was too large. How many devices there were
        is then in values (e.g., disks_seen).
    """

    def size() -> int:
        return len(json.dumps({name: fitted[name] for name in fitted if name not in UNCOUNTED}))

    fitted: Row = {
        name: copy(part) if isinstance(part, (dict, list)) else part for name, part in row.items()
    }
    if size() <= MAX_ROW_CHARS:
        return fitted
    for group in ("disks", "nfs", "network", "filesystems"):
        if group in fitted:
            _ = fitted["values"].setdefault(group + "_seen", float(len(fitted[group])))
    while size() > MAX_ROW_CHARS and _drop_one(fitted):
        pass
    return fitted


class Minute:
    """The samples of one minute."""

    def __init__(self, start: int) -> None:
        """Start an empty minute at a time in seconds since 1970."""
        self.start = start
        self.samples = 0
        self._values: Dict[str, List[float]] = {}
        self._groups: Dict[str, Dict[str, Dict[str, List[float]]]] = {}
        self._blocked: Dict[str, int] = {}

    def add(self, sample: Sample) -> None:
        """Add one sample, unless the minute has more than it can hold."""
        if self.samples == MAX_SAMPLES:
            return
        self.samples += 1
        self._collect(self._values, sample.values)
        for group, items in sample.groups.items():
            for item, numbers in items.items():
                self._collect(self._groups.setdefault(group, {}).setdefault(item, {}), numbers)
        for name, count in sample.blocked_names.items():
            self._blocked[name] = max(count, self._blocked.get(name, 0))

    @staticmethod
    def _collect(seen: Dict[str, List[float]], numbers: Dict[str, float]) -> None:
        """Append each number to its list, leaving out what JSON and Postgres can't hold."""
        for name, number in numbers.items():
            if math.isfinite(number):
                seen.setdefault(name, []).append(number)

    def row(self, boot_id: str, facts: Row) -> Row:
        """Return the minute's row.

        Args:
            boot_id: The kernel's identifier of this boot.
            facts: The slow facts (e.g., filesystems) to put in the row as they are.

        Returns:
            The row, without the groups that this server doesn't have.
        """
        values = {name: _summary(name, seen) for name, seen in self._values.items()}
        row: Row = {"t": iso(self.start), "boot_id": boot_id, "n": self.samples}
        for group, items in self._groups.items():
            summaries = {
                item: {name: _summary(name, seen) for name, seen in numbers.items()}
                for item, numbers in items.items()
            }
            if len(summaries) > MAX_ITEMS:
                values[group + "_seen"] = float(len(summaries))
            if summaries:
                row[group] = _busiest(summaries, BUSIEST_BY[group])
        row["values"] = values
        if self._blocked:
            most = sorted(self._blocked.items(), key=lambda pair: (-pair[1], pair[0]))
            row["blocked_names"] = dict(most[:MAX_NAMES])
        for name, fact in facts.items():
            # A count of devices belongs with the others.
            (values if name.endswith("_seen") else row)[name] = fact
        return fit(row)


class WaitingRequests:
    """Estimate how many NFS requests on each mount have no answer yet.

    The kernel counts requests sent and answers received, but a reconnect leaves the two apart
    for good. The smallest recent difference stands for "nothing waiting". Only readings in which
    the server answered something count as recent, about 10 minutes of them. A stall therefore
    shows up in full for as long as it lasts, and an old difference drops out. If only some
    requests hang while others are answered, they drop out after 10 minutes too, since the
    counters can't tell them from an old difference.

    An NFSv4 client also counts what it sends in reply to the server's own calls, so its
    difference grows while nothing waits. There only the last reading with an answer counts, and
    requests that hang while others are answered don't show at all.
    """

    def __init__(self, keep: int = 60) -> None:
        """Remember the given number of readings for each mount."""
        self._keep = keep
        self._recent: Dict[str, Deque[int]] = {}
        self._replies: Dict[str, int] = {}

    def update(self, reading: Reading) -> Dict[str, float]:
        """Return the requests waiting on each mount.

        Args:
            reading: The newest reading.

        Returns:
            The number for each mount whose connections the kernel counts.
        """
        waiting = {}
        for mount, counts in reading.nfs.items():
            if "sends" not in counts:
                continue
            apart = counts["sends"] - counts["replies"]
            recent = self._recent.setdefault(mount, deque(maxlen=self._keep))
            if counts["replies"] < self._replies.get(mount, 0):
                recent.clear()  # mounted again, with new counters
            if not recent or counts["replies"] != self._replies[mount]:
                if counts.get("v4"):
                    recent.clear()
                recent.append(apart)
            self._replies[mount] = counts["replies"]
            waiting[mount] = float(max(0, apart - min(recent)))
        for gone in set(self._recent) - set(waiting):
            del self._recent[gone], self._replies[gone]
        return waiting

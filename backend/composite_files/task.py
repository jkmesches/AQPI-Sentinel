"""The background task that counts yesterday's composite files, and the report's view of it.

Each folder is listed once a day, some time after the UTC day ends so that a late file still
counts. A listing that fails is saved as an unknown count and tried again a few times. Nothing
here opens an alarm or reaches the availability figures.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg

from ..storage_io import StorageBusyError, StorageIO
from .count import (
    DAY_S,
    NOT_COUNTED,
    DayCount,
    FileSet,
    NameRule,
    UnrecognizedNamesError,
    count_names,
    day_folder,
    describe,
    list_names,
)
from .store import StoredCount, load_counts, save_count

log = logging.getLogger(__name__)

Clock = Callable[[], datetime]

# How long after a UTC day ends the report turns to it. Yesterday is counted from 02:00 UTC,
# and the extra hour leaves room for the timer's tick, so a report sent near then has a count.
REPORT_DELAY = timedelta(hours=3)
# The email waits for the saved counts no longer than this.
REPORT_TIMEOUT_S = 5.0


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class CountSettings:
    """When the folders are listed, and the limits on it.

    Attributes:
        hour_utc: The hour after which yesterday is counted, 0 to 23.
        max_attempts: Listings tried per composite and day, at least 1.
        retry_gap_s: Seconds between those tries.
        tick_s: Seconds between looks at what is due, above 0.
        list_timeout_s: Seconds one listing may take, above 0.
        max_entries: The most entries read from one folder.
        db_timeout_s: Seconds one look-up or write in Postgres may take, above 0.
    """

    hour_utc: int = 2
    max_attempts: int = 3
    retry_gap_s: float = 3600.0
    tick_s: float = 300.0
    list_timeout_s: float = 5.0
    max_entries: int = 20_000
    db_timeout_s: float = 30.0


class CompositeCountTask:
    """Counts the last finished UTC day on a timer.

    Args:
        pool: The database pool.
        sets: The composites to count.
        rule: How their files are named and how often one is due.
        settings: The schedule and limits.
        clock: The current time with a zone, replaceable in tests.
    """

    def __init__(
        self,
        pool: asyncpg.Pool,
        sets: tuple[FileSet, ...],
        rule: NameRule,
        settings: CountSettings | None = None,
        clock: Clock = _utc_now,
    ) -> None:
        self._pool = pool
        self._sets = sets
        self._rule = rule
        self._settings = settings or CountSettings()
        self._clock = clock
        # One thread of its own. A listing stuck on a stalled mount holds it, and later ones
        # are refused at once, so stuck reads cannot pile up or use the checks' threads.
        self._io = StorageIO(workers=1, max_in_flight=1)
        self._task: asyncio.Task[None] | None = None
        # Kept here as well as in Postgres, so a write that fails does not lead to a listing
        # on each tick.
        self._tried: dict[tuple[date, str], StoredCount] = {}

    async def start(self) -> None:
        """Start the timer. Starting twice does nothing."""
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="composite-count")
            log.info(
                "composite count: armed for %02d:00 UTC, %d folders",
                self._settings.hour_utc,
                len(self._sets),
            )

    async def stop(self) -> None:
        """Stop the timer. Safe to call twice."""
        task, self._task = self._task, None
        if task is not None:
            _ = task.cancel()
            _ = await asyncio.gather(task, return_exceptions=True)

    async def run_due(self) -> list[str]:
        """List each folder that is due now and save its count.

        Returns:
            The keys of the composites listed.
        """
        now = self._clock().astimezone(UTC)
        if now.hour < self._settings.hour_utc:
            return []
        day = now.date() - timedelta(days=1)
        async with asyncio.timeout(self._settings.db_timeout_s):
            stored = await load_counts(self._pool, day)
        self._tried = {k: v for k, v in self._tried.items() if k[0] == day}
        listed = []
        for file_set in self._sets:
            saved, tried = stored.get(file_set.key), self._tried.get((day, file_set.key))
            if tried is not None and (saved is None or saved.attempts < tried.attempts):
                await self._save(day, file_set.key, tried)  # an earlier save failed
            known = [k for k in (saved, tried) if k is not None]
            last = max(known, key=_attempts, default=None)
            if not self._due(last, now):
                continue
            try:
                count = await self._count(file_set, day)
            except StorageBusyError:
                # An earlier listing is still stuck, so this folder was not tried. It stays due.
                log.info("composite count: %s %s waits for a stuck listing", day, file_set.key)
                continue
            result = StoredCount(count, last.attempts + 1 if last else 1, now)
            self._tried[day, file_set.key] = result
            listed.append(file_set.key)
            log.info(
                "composite count: %s %s %s",
                day,
                file_set.key,
                describe(count, self._rule.cadence_s),
            )
            await self._save(day, file_set.key, result)
        return listed

    def _due(self, last: StoredCount | None, now: datetime) -> bool:
        if last is None:
            return True
        if last.count.reason is None or last.attempts >= self._settings.max_attempts:
            return False
        return (now - last.attempted_at).total_seconds() >= self._settings.retry_gap_s

    async def _count(self, file_set: FileSet, day: date) -> DayCount:
        """List and count one folder, turning a failed listing into an unknown count.

        Raises:
            StorageBusyError: If an earlier listing still holds the thread.
        """
        folder = day_folder(file_set.folder, day)
        limits = self._settings
        try:
            names = await self._io.run(
                list_names, folder, limits.max_entries, timeout_s=limits.list_timeout_s
            )
            return count_names(names, day, self._rule)
        except (OSError, UnrecognizedNamesError) as err:
            reason = _reason(err)
            log.warning("composite count: %s %s: %s (%r)", day, file_set.key, reason, err)
            return DayCount(DAY_S // self._rule.cadence_s, (), reason)

    async def _save(self, day: date, key: str, result: StoredCount) -> None:
        try:
            async with asyncio.timeout(self._settings.db_timeout_s):
                await save_count(self._pool, day, key, result)
        except Exception:
            log.exception("composite count: could not save %s %s", day, key)

    async def _loop(self) -> None:
        while True:  # service loop
            try:
                _ = await self.run_due()
            except Exception:
                log.exception("composite count: tick failed")
            await asyncio.sleep(self._settings.tick_s)


def _reason(err: OSError | UnrecognizedNamesError) -> str:
    """Say in the report's words why a folder could not be counted."""
    if isinstance(err, UnrecognizedNamesError):
        return "the file names were not recognized"
    if isinstance(err, TimeoutError):
        return "the storage did not answer in time"
    if isinstance(err, FileNotFoundError):
        return "the day's folder was not found"
    return "the day's folder could not be read"


def _attempts(stored: StoredCount) -> int:
    return stored.attempts


def configured_sets(root: Path) -> tuple[FileSet, ...]:
    """Return the composites this deployment counts, under the archive root `root`."""
    from .. import config as cfg  # noqa: PLC0415  # read late, after the profile is applied

    return tuple(
        FileSet(key, label, root / rel) for key, (label, rel) in cfg.COMPOSITE_FILE_SETS.items()
    )


def configured_rule() -> NameRule:
    """Return how this deployment's composite files are named."""
    from .. import config as cfg  # noqa: PLC0415  # as above

    return NameRule(re.compile(cfg.COMPOSITE_FILE_TS_RE), cfg.COMPOSITE_FILE_CADENCE_S)


async def report_counts(
    pool: asyncpg.Pool, until: datetime, sets: tuple[FileSet, ...], rule: NameRule
) -> dict[str, Any]:
    """Build the report's section for the last UTC day that ended REPORT_DELAY before `until`.

    A composite with no saved count is reported as unknown. So are all of them when the table
    cannot be read in time, so that a fault here never costs the reader the rest of the report.

    Args:
        pool: The database pool.
        until: The end of the report's window, with a zone.
        sets: The composites to report, in order.
        rule: How often a file is due.

    Returns:
        `day` (ISO date) and `rows`, each with `key`, `label`, `present` and `expected`,
        `missing` (ISO times), and `description`.
    """
    day = (until.astimezone(UTC) - REPORT_DELAY).date() - timedelta(days=1)
    unread = NOT_COUNTED
    stored: dict[str, StoredCount] = {}
    try:
        async with asyncio.timeout(REPORT_TIMEOUT_S):
            stored = await load_counts(pool, day)
    except Exception:
        log.exception("composite count: could not read the counts for %s", day)
        unread = "the saved count could not be read"
    rows = []
    for file_set in sets:
        saved = stored.get(file_set.key)
        count = saved.count if saved else DayCount(DAY_S // rule.cadence_s, (), unread)
        rows.append(
            {
                "key": file_set.key,
                "label": file_set.label,
                "present": count.present,
                "expected": count.expected,
                "missing": [t.isoformat() for t in count.missing],
                "description": describe(count, rule.cadence_s),
            }
        )
    return {"day": day.isoformat(), "rows": rows}


def build_task(pool: asyncpg.Pool, root: Path) -> CompositeCountTask:
    """Build the task from `backend.config`.

    Args:
        pool: The database pool.
        root: The main archive root (`SETTINGS.backend_root`).

    Returns:
        A task that has not been started.
    """
    return CompositeCountTask(pool, configured_sets(root), configured_rule())

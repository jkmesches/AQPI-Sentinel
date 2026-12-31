"""Retention — offload aged rows to cold storage, then reclaim the hot DB.

Why this exists: `check_runs` and `metric_samples` are append-only and grow
~28k and ~72k rows/day respectively. Between 2026-05-16 and 2026-08-08 they
reached 2.2M and 6.0M rows (3.5GB combined). That is survivable on its own,
but it is the same growth curve that turned an unindexed sort in
`latest_per_check()` into a disk-full outage, and the LXC's local disk is the
scarce resource. See docs/MAINTENANCE.md "Disk space".

**Offload, not delete.** Nothing leaves the system without first being written
to `SETTINGS.cold_root` (production: the NFS share on Erebor, 2.5TB) as
gzipped CSV, with the file fsync'd and its COPY row count verified against
what we are about to remove. If the export fails or the counts disagree, the
delete does not run. Restoring is a plain `COPY ... FROM` — see the runbook.

Sweeps are bounded by a snapshot taken before the export (`id <= max_id` for
check_runs), so rows written while a sweep is in flight are never inside its
delete predicate. Deletes are chunked to keep transactions short.

Note on disk: deleting rows returns space to Postgres' free space map, not to
the filesystem — steady-state size stops growing rather than shrinking. That
is the intent. Reclaiming to the OS needs VACUUM FULL (exclusive lock, needs
free space equal to the table); the runbook covers it as a rare operation.
"""
from __future__ import annotations
import asyncio
import contextlib
import gzip
import logging
import os
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TypeVar

import asyncpg

from backend.config import VITALS_SERVERS
from backend.storage_io import (STORAGE_IO, StorageBusyError, StorageNotMountedError,
                                require_marker)
from backend.vitals.store import delete_old_minutes

log = logging.getLogger(__name__)
T = TypeVar("T")

# Rows per DELETE statement. Matches reprocess_engine's CHUNK for the same
# reason: short transactions, no long-held locks on a live table.
CHUNK = 5_000

# COPY output is gathered to this size before each write to the cold store, so
# a sweep of millions of rows makes a few hundred calls to the store's pool.
FLUSH_BYTES = 4 * 1024 * 1024
# A 4 MB write or a mkdir that takes a minute is a stalled share. The whole
# COPY of a 60-day backlog took under a minute on the reference deployment,
# so half an hour means it is stuck. Either way the sweep exports nothing and
# deletes nothing, and the next day's sweep tries again.
FILE_TIMEOUT_S = 60.0
EXPORT_TIMEOUT_S = 1800.0
# How long the sweep waits for one of the stores' call slots, which archive
# saves share. The same minute as FILE_TIMEOUT_S: a pool that frees no slot in
# that time is held by a stalled share, and the sweep gives up for the day.
SLOT_WAIT_S = FILE_TIMEOUT_S
# Archive files removed per call to the stores' pool. Kept small because it
# bounds the window in which a frame saved again can lose its file, which is
# one chunk's unlinks, and each chunk costs one query.
UNLINK_CHUNK = 200


class OffloadError(RuntimeError):
    """Export failed or did not verify. The delete phase must not run."""


def _cutoff(days: int, now: datetime) -> datetime:
    return now - timedelta(days=days)


async def _on_pool(fn: Callable[..., T], *args: object) -> T:
    """Run `fn(*args)` on the stores' pool, waiting up to SLOT_WAIT_S for a slot.

    Archive saves give up at once when the pool is full, because a capture
    must not wait. The sweep can wait, and giving up would leave the rows in
    the table for another day.

    Args:
        fn: A blocking function.
        *args: Its arguments.

    Returns:
        What `fn` returned.

    Raises:
        StorageBusyError: When no slot frees up within SLOT_WAIT_S.
        TimeoutError: When the call takes longer than FILE_TIMEOUT_S.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + SLOT_WAIT_S
    delay = 0.05
    while True:  # ends at the deadline
        try:
            return await STORAGE_IO.run(fn, *args, timeout_s=FILE_TIMEOUT_S)
        except StorageBusyError:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise
            await asyncio.sleep(min(delay, remaining))
            delay = min(delay * 2, 1.0)


class _GzipSink:
    """Takes COPY output and writes it gzipped to `part` through the stores' pool.

    Args:
        part: The file to write, beside its final name.
    """

    def __init__(self, part: Path) -> None:
        self._part = part
        self._fh: gzip.GzipFile | None = None
        self._buf = bytearray()
        # A call that times out runs on in its thread. `_stop` tells a late
        # finish not to publish, and `_finishing` hands the file to the finish,
        # so a discard never closes it from a second thread.
        self._stop = threading.Event()
        self._finishing = threading.Event()

    async def open(self) -> None:
        """Create the parent folder and open the gzip stream."""
        _ = await _on_pool(_mkdir, self._part.parent)
        self._fh = await _on_pool(gzip.open, self._part, "wb", 6)

    async def write(self, data: bytes) -> None:
        """Take one chunk of COPY output. asyncpg awaits this per message."""
        self._buf += data
        if len(self._buf) >= FLUSH_BYTES:
            await self._flush()

    async def publish(self, dest: Path) -> None:
        """Write what is left, fsync, and rename to `dest`.

        Args:
            dest: The export's final name.

        Raises:
            OffloadError: When the file was never opened or came out empty.
            StorageBusyError: When no slot frees up.
            TimeoutError: When the store gives no answer. The finish then
                removes the file instead of renaming it, if it ever runs on.
        """
        await self._flush()
        if self._fh is None:
            raise OffloadError(f"export to {dest.name} was never opened")
        try:
            _ = await _on_pool(self._finish, self._fh, dest)
        except TimeoutError:
            self._stop.set()
            raise

    async def discard(self) -> None:
        """Close and remove the part file, as far as the store answers."""
        self._stop.set()
        if self._finishing.is_set():
            return  # the finish removes the file itself, now or once the store answers
        try:
            # No wait for a slot: a .part left behind is never read as an export.
            await STORAGE_IO.run(self._discard, timeout_s=FILE_TIMEOUT_S)
        except (StorageBusyError, TimeoutError, OSError) as e:
            log.warning("retention: could not remove %s (%s)", self._part,
                        str(e) or "timed out")

    async def _flush(self) -> None:
        if not self._buf or self._fh is None:
            return
        chunk, self._buf = bytes(self._buf), bytearray()
        _ = await _on_pool(self._fh.write, chunk)

    def _finish(self, fh: gzip.GzipFile, dest: Path) -> None:
        """Close, fsync and rename the file to `dest`. Runs on the pool.

        The file is removed instead when the sweep gave up first, since rows
        it kept would then sit in two exports once the next sweep ran.

        Args:
            fh: The open gzip stream.
            dest: The export's final name.

        Raises:
            OffloadError: When the sweep gave up first, or the file came out empty.
        """
        self._finishing.set()
        published = False
        try:
            if self._stop.is_set():
                raise OffloadError(f"export to {dest.name} was abandoned before it finished")
            fh.close()
            with open(self._part, "rb") as f:
                os.fsync(f.fileno())
            if self._part.stat().st_size == 0:
                raise OffloadError(f"export to {dest.name} produced an empty file")
            # Again as late as possible: a close or fsync stalled on the share
            # returns long after the sweep gave up.
            if self._stop.is_set():
                raise OffloadError(f"export to {dest.name} was abandoned after its time limit")
            os.replace(self._part, dest)
            published = True
        finally:
            if not published:
                with contextlib.suppress(OSError):  # the error above is the one raised
                    self._part.unlink(missing_ok=True)

    def _discard(self) -> None:
        """Close and remove an export that will not be published. Runs on the pool."""
        if self._fh is not None:
            self._fh.close()
        self._part.unlink(missing_ok=True)


def _mkdir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


async def _require_store(root: Path, marker: str | None) -> None:
    """Raise OffloadError unless the store at `root` holds its marker file.

    Args:
        root: The cold or archive store's root.
        marker: SETTINGS.storage_marker, or None for no test.

    Raises:
        OffloadError: When the marker is missing or the store gives no answer.
    """
    if not marker:
        return
    try:
        _ = await _on_pool(require_marker, root, marker)
    except StorageNotMountedError as e:
        raise OffloadError(str(e)) from e
    except (StorageBusyError, TimeoutError) as e:
        raise OffloadError(f"{root} gave no answer: {str(e) or 'timed out'}") from e


async def _export_query(pool: asyncpg.Pool, query: str, args: list[Any], dest: Path) -> int:
    """COPY the results of `query` to a gzipped CSV at `dest`. Returns rows.

    Writes to `<dest>.part` and renames only after fsync, so an interrupted
    sweep can never leave a truncated file that looks complete to the
    verification step (or to a human reading the cold store later). The COPY
    streams into the gzip writer, and every call on the cold store goes
    through the stores' pool (backend/storage_io.py), since the store may be a
    `hard` NFS mount that blocks while its server is down.

    Raises:
        OffloadError: When the export fails, stalls or does not verify.
    """
    sink = _GzipSink(dest.with_suffix(dest.suffix + ".part"))
    try:
        await sink.open()
        async with pool.acquire() as conn:
            status = await asyncio.wait_for(
                conn.copy_from_query(query, *args, output=sink.write,
                                     format="csv", header=True),
                EXPORT_TIMEOUT_S)
        # asyncpg returns the COPY command tag, e.g. "COPY 12345".
        try:
            n = int(str(status).split()[-1])
        except (ValueError, IndexError) as e:
            raise OffloadError(f"could not parse COPY status {status!r}") from e
        await sink.publish(dest)
    except (StorageBusyError, TimeoutError) as e:
        await sink.discard()
        raise OffloadError(f"the cold store gave no answer exporting {dest.name}: "
                           f"{str(e) or 'timed out'}") from e
    except Exception:
        # Not on cancellation: a shutdown should not wait on a stalled share,
        # and a .part left behind is never read as an export.
        await sink.discard()
        raise
    return n


async def _delete_chunked(pool, table: str, where: str, args: list[Any]) -> int:
    """DELETE ... WHERE <where>, CHUNK rows at a time. Returns rows removed.

    ctid-based so it works on metric_samples, which has no primary key.
    """
    removed = 0
    while True:
        status = await pool.execute(
            f"""
            DELETE FROM {table} WHERE ctid IN (
                SELECT ctid FROM {table} WHERE {where} LIMIT {CHUNK}
            )
            """,
            *args,
        )
        n = int(str(status).split()[-1])
        removed += n
        if n == 0:
            return removed
        # Yield so a sweep never starves the scheduler's write path.
        await asyncio.sleep(0)


async def offload_check_runs(pool: asyncpg.Pool, cold_root: Path, cutoff: datetime, *,
                             marker: str | None) -> dict[str, Any]:
    """Export + drop check_runs older than `cutoff`.

    Args:
        pool: The store's pool.
        cold_root: Where exports go.
        cutoff: Rows that finished before this are offloaded.
        marker: SETTINGS.storage_marker, which must be in `cold_root` first.

    Returns:
        The table, the rows removed and the export's path.

    Raises:
        OffloadError: When the cold store is not attached, gives no answer, or
            the export does not verify. Nothing is deleted then.
    """
    row = await pool.fetchrow(
        "SELECT max(id) AS max_id, count(*) AS n FROM check_runs WHERE finished_at < $1",
        cutoff,
    )
    if not row or not row["n"]:
        return {"table": "check_runs", "rows": 0}
    max_id, expect = row["max_id"], row["n"]

    span = await pool.fetchrow(
        "SELECT min(finished_at) AS lo, max(finished_at) AS hi FROM check_runs "
        "WHERE id <= $1 AND finished_at < $2",
        max_id, cutoff,
    )
    stamp = f"{span['lo']:%Y%m%dT%H%M%S}_{span['hi']:%Y%m%dT%H%M%S}"
    dest = cold_root / "check_runs" / f"check_runs_{stamp}.csv.gz"

    await _require_store(cold_root, marker)
    exported = await _export_query(
        pool,
        """
        SELECT id, check_id, target, stage, status, started_at,
               finished_at, summary, payload, artifacts
        FROM check_runs
        WHERE id <= $1 AND finished_at < $2
        ORDER BY id
        """,
        [max_id, cutoff],
        dest,
    )
    if exported != expect:
        raise OffloadError(
            f"check_runs export wrote {exported} rows, expected {expect} — "
            f"keeping {dest} and skipping the delete"
        )

    removed = await _delete_chunked(
        pool, "check_runs", "id <= $1 AND finished_at < $2", [max_id, cutoff]
    )
    log.info("retention: offloaded %d check_runs to %s", removed, dest.name)
    return {"table": "check_runs", "rows": removed, "file": str(dest)}


async def offload_metric_samples(pool: asyncpg.Pool, cold_root: Path, cutoff: datetime, *,
                                 marker: str | None) -> dict[str, Any]:
    """Export + drop metric_samples older than `cutoff`.

    No id column here, so the sweep is bounded by `ts` alone. That holds
    because every insert stamps ts at write time, so nothing lands behind the
    cutoff while the sweep runs.

    Args:
        pool: The store's pool.
        cold_root: Where exports go.
        cutoff: Samples taken before this are offloaded.
        marker: SETTINGS.storage_marker, which must be in `cold_root` first.

    Returns:
        The table, the rows removed and the export's path.

    Raises:
        OffloadError: When the cold store is not attached, gives no answer, or
            the export does not verify. Nothing is deleted then.
    """
    row = await pool.fetchrow(
        "SELECT count(*) AS n, min(ts) AS lo, max(ts) AS hi FROM metric_samples WHERE ts < $1",
        cutoff,
    )
    if not row or not row["n"]:
        return {"table": "metric_samples", "rows": 0}
    expect = row["n"]

    stamp = f"{row['lo']:%Y%m%dT%H%M%S}_{row['hi']:%Y%m%dT%H%M%S}"
    dest = cold_root / "metric_samples" / f"metric_samples_{stamp}.csv.gz"

    await _require_store(cold_root, marker)
    exported = await _export_query(
        pool,
        """
        SELECT ts, check_id, target, metric, value
        FROM metric_samples
        WHERE ts < $1
        ORDER BY ts
        """,
        [cutoff],
        dest,
    )
    if exported != expect:
        raise OffloadError(
            f"metric_samples export wrote {exported} rows, expected {expect} — "
            f"keeping {dest} and skipping the delete"
        )

    removed = await _delete_chunked(pool, "metric_samples", "ts < $1", [cutoff])
    log.info("retention: offloaded %d metric_samples to %s", removed, dest.name)
    return {"table": "metric_samples", "rows": removed, "file": str(dest)}


async def prune_archive(pool: asyncpg.Pool, archive_root: Path, cutoff: datetime, *,
                        marker: str | None) -> dict[str, Any]:
    """Drop archived images not seen since `cutoff`.

    Opt-in via SENTINEL_ARCHIVE_RETENTION_DAYS, which was parsed into config
    but read by nothing until 2026-08-08, a documented knob that silently did
    nothing. Production leaves it unset (permanent) because the archive now
    lives on the NFS share, where 18GB is not worth pruning.

    Keyed on `last_seen_at`, not `first_seen_at`: images are content-addressed
    and deduped, so a frame that keeps recurring upstream stays live no matter
    how long ago it first appeared.

    Args:
        pool: The store's pool.
        archive_root: The archive's root.
        cutoff: Images not seen since this are dropped.
        marker: SETTINGS.storage_marker, which must be in `archive_root` before
            any row is deleted, so rows never go while their files stay put on a
            share that is not attached.

    Returns:
        The table, the rows dropped and the bytes freed.

    Raises:
        OffloadError: When the archive store is not attached or gives no answer.
    """
    await _require_store(archive_root, marker)

    # Rows first, files after the commit. The other way round, a delete that
    # failed (a reference added since, or the database down) left rows whose
    # files were gone, and every sweep repeated it; a file left after a
    # committed delete only costs disk. FOR UPDATE makes a capture that sees
    # one of these frames again wait for the commit, so the DELETEs never take
    # a frame seen after the SELECT.
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            "SELECT sha256, ext FROM image_archive WHERE last_seen_at < $1 FOR UPDATE", cutoff)
        shas = [r["sha256"] for r in rows]
        if shas:
            await conn.execute("DELETE FROM image_observations WHERE sha256 = ANY($1::text[])",
                               shas)
            await conn.execute("DELETE FROM image_index WHERE sha256 = ANY($1::text[])", shas)
            await conn.execute("DELETE FROM image_archive WHERE sha256 = ANY($1::text[])", shas)
    if not shas:
        return {"table": "image_archive", "rows": 0, "bytes": 0}

    freed = await _unlink_unclaimed(pool, archive_root, rows)
    log.info("retention: pruned %d archived images (%.1f MB)", len(shas), freed / 1e6)
    return {"table": "image_archive", "rows": len(shas), "bytes": freed}


async def _unlink_unclaimed(pool: asyncpg.Pool, archive_root: Path,
                            rows: list[asyncpg.Record]) -> int:
    """Remove the files of pruned rows, a chunk at a time.

    A capture that found a frame's file just before the delete skips the write
    and then puts its row back, so each chunk first drops the frames whose
    rows are back. The window left is one chunk's unlinks, and the next
    capture of that frame writes the file again.

    Args:
        pool: The store's pool.
        archive_root: The archive's root.
        rows: The deleted rows' sha256 and ext.

    Returns:
        The bytes freed.
    """
    # A chunk that times out keeps running in its thread, which stops at its
    # next file once this is set, rather than unlinking frames saved later.
    stop = threading.Event()
    freed = 0
    for start in range(0, len(rows), UNLINK_CHUNK):
        chunk = rows[start:start + UNLINK_CHUNK]
        back = {r["sha256"] for r in await pool.fetch(
            "SELECT sha256 FROM image_archive WHERE sha256 = ANY($1::text[])",
            [r["sha256"] for r in chunk])}
        paths = [archive_root / r["sha256"][:2] / f"{r['sha256']}.{r['ext']}"
                 for r in chunk if r["sha256"] not in back]
        try:
            freed += await _on_pool(_unlink_all, paths, stop)
        except (StorageBusyError, TimeoutError):
            stop.set()
            # The rows are gone, so the files are only disk, and an orphan sweep
            # can remove them once the store answers.
            log.warning("retention: the archive store gave no answer; %d image files "
                        "outlive their rows", len(rows) - start)
            break
    return freed


def _unlink_all(paths: list[Path], stop: threading.Event) -> int:
    """Remove each file until `stop` is set, and return the bytes freed. Runs on the pool."""
    freed = 0
    for path in paths:
        if stop.is_set():
            break
        try:
            freed += path.stat().st_size
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            log.warning("retention: could not unlink %s", path, exc_info=True)
    return freed


async def run_once(pool, *, settings, now: datetime | None = None) -> list[dict]:
    """One full sweep. Safe to call by hand; that's what the admin path does."""
    now = now or datetime.now(timezone.utc)
    results: list[dict] = []

    if settings.db_retention_days:
        cutoff = _cutoff(settings.db_retention_days, now)
        for fn in (offload_check_runs, offload_metric_samples):
            try:
                results.append(await fn(pool, settings.cold_root, cutoff,
                                        marker=settings.storage_marker))
            except Exception as e:
                # One table failing must not block the other, and must not
                # take the backend down — this runs unattended.
                log.exception("retention: %s failed", fn.__name__)
                results.append({"table": fn.__name__, "error": str(e)})

    if settings.archive_retention_days:
        cutoff = _cutoff(settings.archive_retention_days, now)
        try:
            results.append(await prune_archive(pool, settings.archive_root, cutoff,
                                               marker=settings.storage_marker))
        except Exception as e:
            log.exception("retention: prune_archive failed")
            results.append({"table": "image_archive", "error": str(e)})

    if VITALS_SERVERS:
        # Not offloaded first, unlike the tables above (Joseph, 2026-12-30). The
        # 10-minute averages stay.
        try:
            removed = await delete_old_minutes(pool, now, CHUNK)
            log.info("retention: deleted %d one-minute vitals rows", removed)
            results.append({"table": "vitals_minutes", "rows": removed})
        except Exception as e:
            log.exception("retention: vitals failed")
            results.append({"table": "vitals_minutes", "error": str(e)})

    return results


class RetentionTask:
    """Daily sweep at `settings.retention_hour_utc`.

    Deliberately a wall-clock hour rather than an interval: a restart-driven
    interval timer would re-run the sweep on every deploy, and the sweep is
    the one background job that deletes things.
    """

    def __init__(self, pool, settings):
        self._pool = pool
        self._settings = settings
        self._task: asyncio.Task | None = None
        self._last_run_date = None

    async def start(self) -> None:
        if not (
            self._settings.db_retention_days
            or self._settings.archive_retention_days
            or VITALS_SERVERS
        ):
            log.info("retention: no retention configured — sweep disabled")
            return
        self._task = asyncio.create_task(self._loop())
        log.info(
            "retention: daily sweep armed for %02d:00 UTC (db=%s days, archive=%s days)",
            self._settings.retention_hour_utc,
            self._settings.db_retention_days or "off",
            self._settings.archive_retention_days or "off",
        )

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        while True:
            try:
                now = datetime.now(timezone.utc)
                if (now.hour == self._settings.retention_hour_utc
                        and self._last_run_date != now.date()):
                    self._last_run_date = now.date()
                    await run_once(self._pool, settings=self._settings, now=now)
                await asyncio.sleep(300)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("retention: sweep loop error")
                await asyncio.sleep(300)

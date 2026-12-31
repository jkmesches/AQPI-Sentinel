"""Postgres access for the vitals: tables `vitals_minutes`, `vitals_10min`, and `vitals_contact`."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import asyncpg

from .averages import BUCKET, Sample, average, bucket_of
from .health import Contact
from .message import Message, Row

# One-minute rows are kept this long, and the 10-minute averages for good (Joseph, 2026-12-30).
KEEP_MINUTES = timedelta(days=90)
# Names this module's advisory locks, whose second key is the server's number.
_LOCK_CLASS = 0x56495441

_INSERT = """
INSERT INTO vitals_minutes (server_no, t, n, boot_id, readings)
SELECT $1, * FROM unnest($2::timestamptz[], $3::smallint[], $4::text[], $5::jsonb[])
ON CONFLICT (server_no, t) DO NOTHING
RETURNING t
"""
_BUCKET_ROWS = """
SELECT m.t, m.n, m.boot_id, m.readings::text AS readings
FROM unnest($2::timestamptz[]) AS b(start)
JOIN vitals_minutes m ON m.server_no = $1 AND m.t >= b.start AND m.t < b.start + $3::interval
ORDER BY m.t
"""
_UPSERT_AVERAGE = """
INSERT INTO vitals_10min (server_no, t, n, minutes, boot_id, readings)
VALUES ($1, $2, $3, $4, $5, $6::text::jsonb)
ON CONFLICT (server_no, t) DO UPDATE SET
  n = EXCLUDED.n, minutes = EXCLUDED.minutes, boot_id = EXCLUDED.boot_id,
  readings = EXCLUDED.readings
"""
_UPSERT_CONTACT = """
INSERT INTO vitals_contact (server_no, received_at, clock_offset_s, script, refused_since)
VALUES ($1, $2, $3, $4, $5)
ON CONFLICT (server_no) DO UPDATE SET
  received_at = EXCLUDED.received_at, clock_offset_s = EXCLUDED.clock_offset_s,
  script = EXCLUDED.script,
  refused_since = CASE WHEN NOT $6::boolean THEN
    COALESCE(vitals_contact.refused_since, EXCLUDED.refused_since) END
"""
_LATEST = """
SELECT s.server_no, c.received_at, c.clock_offset_s, c.script, c.refused_since,
       m.t, m.n, m.boot_id, m.readings, first.t AS first_t
FROM unnest($1::smallint[]) AS s(server_no)
LEFT JOIN vitals_contact c ON c.server_no = s.server_no
LEFT JOIN LATERAL (
  SELECT t, n, boot_id, readings FROM vitals_minutes
  WHERE server_no = s.server_no ORDER BY t DESC LIMIT 1
) m ON true
LEFT JOIN LATERAL (
  SELECT t FROM vitals_10min WHERE server_no = s.server_no ORDER BY t LIMIT 1
) first ON true
"""
# As text, because a long range is decoded outside the event loop.
_MINUTES = """
SELECT t, n, 1 AS minutes, boot_id, readings::text AS readings FROM vitals_minutes
WHERE server_no = $1 AND t >= $2 AND t < $3 ORDER BY t
"""
_AVERAGES = """
SELECT t, n, minutes, boot_id, readings::text AS readings FROM vitals_10min
WHERE server_no = $1 AND t >= $2 AND t < $3 ORDER BY t
"""
_DELETE = """
DELETE FROM vitals_minutes WHERE ctid = ANY(ARRAY(
  SELECT ctid FROM vitals_minutes WHERE server_no = $1 AND t < $2 LIMIT $3))
"""


@dataclass(frozen=True)
class Latest:
    """The newest that is stored for one server.

    Attributes:
        contact: Its last message, or None when it has never sent one.
        newest: Its newest one-minute row, or None when it has none.
        first_at: The start of its history, or None when it has none.
    """

    contact: Contact | None
    newest: Sample | None
    first_at: datetime | None


@dataclass(frozen=True)
class RawSample:
    """A stored row whose readings are still JSON text."""

    t: datetime
    n: int
    minutes: int
    boot_id: str | None
    data: str

    def decoded(self) -> Sample:
        """Return the row with its readings decoded."""
        return Sample(self.t, self.n, self.minutes, self.boot_id, json.loads(self.data))


async def save_message(
    conn: asyncpg.Connection, number: int, message: Message, received_at: datetime
) -> int:
    """Store a message's rows, and bring the averages they fall in up to date.

    All of it is one transaction, and messages from one server wait for each other, so an average
    always matches the rows it covers. A minute that is already stored keeps its first row.

    Args:
        conn: A connection with Sentinel's jsonb codec.
        number: The server's number.
        message: The message.
        received_at: When it arrived, with a zone.

    Returns:
        How many of the rows were new.
    """
    offset = (message.sent_at - received_at).total_seconds() if message.sent_at else None
    async with conn.transaction():
        _ = await conn.execute("SELECT pg_advisory_xact_lock($1, $2)", _LOCK_CLASS, number)
        new = await _insert(conn, number, message.rows)
        if new:
            await _average(conn, number, new)
        _ = await conn.execute(
            _UPSERT_CONTACT,
            number,
            received_at,
            offset,
            message.script,
            received_at if message.refused and not message.rows else None,
            bool(message.rows),
        )
    return len(new)


async def load_latest(conn: asyncpg.Connection, numbers: Sequence[int]) -> dict[int, Latest]:
    """Read what is newest for some servers.

    Args:
        conn: A connection with Sentinel's jsonb codec.
        numbers: The servers' numbers.

    Returns:
        One entry per number, also for a server that has never sent a message.
    """
    return {r["server_no"]: _latest(r) for r in await conn.fetch(_LATEST, list(numbers))}


async def load_samples(
    conn: asyncpg.Connection, number: int, start: datetime, end: datetime, *, minutes: bool
) -> list[RawSample]:
    """Read one server's rows in time order.

    Args:
        conn: A connection.
        number: The server's number.
        start: The first time to read.
        end: The time to stop before.
        minutes: Read the one-minute rows in place of the 10-minute averages.

    Returns:
        The rows, with their readings as JSON text.
    """
    rows = await conn.fetch(_MINUTES if minutes else _AVERAGES, number, start, end)
    return [RawSample(r["t"], r["n"], r["minutes"], r["boot_id"], r["readings"]) for r in rows]


async def delete_old_minutes(pool: asyncpg.Pool, now: datetime, chunk: int) -> int:
    """Delete the one-minute rows older than KEEP_MINUTES. Their averages stay.

    Args:
        pool: The database pool.
        now: The current time with a zone.
        chunk: The most rows to delete in one statement, above 0.

    Returns:
        How many rows were deleted.
    """
    removed = 0
    for contact in await pool.fetch("SELECT server_no FROM vitals_contact ORDER BY server_no"):
        while True:
            tag = await pool.execute(_DELETE, contact["server_no"], now - KEEP_MINUTES, chunk)
            deleted = int(tag.rsplit(" ", 1)[-1])
            removed += deleted
            if deleted < chunk:
                break
    return removed


async def _insert(conn: asyncpg.Connection, number: int, rows: Sequence[Row]) -> list[datetime]:
    if not rows:
        return []
    stored = await conn.fetch(
        _INSERT,
        number,
        [r.t for r in rows],
        [r.n for r in rows],
        [r.boot_id for r in rows],
        [r.data for r in rows],
    )
    return [r["t"] for r in stored]


async def _average(conn: asyncpg.Connection, number: int, times: Sequence[datetime]) -> None:
    """Work out again each average that one of these minutes falls in."""
    starts = sorted({bucket_of(t) for t in times})
    grouped: dict[datetime, list[RawSample]] = {start: [] for start in starts}
    for r in await conn.fetch(_BUCKET_ROWS, number, starts, BUCKET):
        grouped[bucket_of(r["t"])].append(RawSample(r["t"], r["n"], 1, r["boot_id"], r["readings"]))

    def combined(rows: Sequence[RawSample]) -> str:
        return json.dumps(average([r.decoded() for r in rows]))

    def averaged() -> list[tuple[object, ...]]:
        return [
            (number, start, sum(r.n for r in rows), len(rows), rows[-1].boot_id, combined(rows))
            for start, rows in grouped.items()
        ]

    # A message can touch 60 averages, whose rows take over a second to decode when they are large.
    await conn.executemany(_UPSERT_AVERAGE, await asyncio.to_thread(averaged))


def _latest(row: Mapping[str, object]) -> Latest:
    received_at, t, data, first_t = row["received_at"], row["t"], row["readings"], row["first_t"]
    contact = newest = None
    if isinstance(received_at, datetime):
        offset, refused_since = row["clock_offset_s"], row["refused_since"]
        contact = Contact(
            received_at,
            offset if isinstance(offset, float) else None,
            str(row["script"]),
            refused_since if isinstance(refused_since, datetime) else None,
        )
    if isinstance(t, datetime) and isinstance(data, dict):
        n, boot_id = row["n"], row["boot_id"]
        newest = Sample(
            t,
            n if isinstance(n, int) else 0,
            1,
            boot_id if isinstance(boot_id, str) else None,
            data,
        )
    return Latest(contact, newest, first_t if isinstance(first_t, datetime) else None)

"""Postgres access for the composite counts, table `composite_file_counts`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

import asyncpg

from .count import DayCount

# A count that was made is never replaced by a later "unknown".
_UPSERT = """
INSERT INTO composite_file_counts
  (utc_day, product, expected, missing, reason, attempts, attempted_at)
VALUES ($1, $2, $3, $4, $5, $6, $7)
ON CONFLICT (utc_day, product) DO UPDATE SET
  expected = EXCLUDED.expected, missing = EXCLUDED.missing, reason = EXCLUDED.reason,
  attempts = EXCLUDED.attempts, attempted_at = EXCLUDED.attempted_at
WHERE composite_file_counts.reason IS NOT NULL
"""
_SELECT = """
SELECT product, expected, missing, reason, attempts, attempted_at
FROM composite_file_counts WHERE utc_day = $1
"""


@dataclass(frozen=True)
class StoredCount:
    """A saved count and the attempts made at it.

    Attributes:
        count: The result of the last attempt.
        attempts: How many times the folder has been listed.
        attempted_at: When it was last listed.
    """

    count: DayCount
    attempts: int
    attempted_at: datetime


async def load_counts(pool: asyncpg.Pool, day: date) -> dict[str, StoredCount]:
    """Read the saved counts for one day.

    Args:
        pool: The database pool.
        day: The UTC day.

    Returns:
        The counts by composite key, without the composites that have none.
    """
    rows = await pool.fetch(_SELECT, day)
    return {
        r["product"]: StoredCount(
            DayCount(r["expected"], tuple(r["missing"]), r["reason"]),
            r["attempts"],
            r["attempted_at"],
        )
        for r in rows
    }


async def save_count(pool: asyncpg.Pool, day: date, key: str, stored: StoredCount) -> None:
    """Save one attempt, replacing an earlier attempt that ended in an unknown count.

    Args:
        pool: The database pool.
        day: The UTC day counted.
        key: The composite's key.
        stored: The result, with the attempts so far including this one.
    """
    count = stored.count
    _ = await pool.execute(
        _UPSERT,
        day,
        key,
        count.expected,
        list(count.missing),
        count.reason,
        stored.attempts,
        stored.attempted_at,
    )

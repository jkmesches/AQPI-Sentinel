"""Postgres access for the skill scores: tables `cosmos_skill_days` and `cosmos_skill_gauges`."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

import asyncpg

from .job import GAUGE_OK, DayResult, DayState, GaugeResult, result_rank
from .scoring import LeadBand, PairScores

_UPSERT_DAY = """
INSERT INTO cosmos_skill_days (
  utc_day, status, reason, attempts, attempted_at, cycles, cycles_unreadable, n,
  model_bias_m, model_rmse_m, model_sd_m, model_p95_m,
  tide_bias_m, tide_rmse_m, tide_sd_m, tide_p95_m, by_lead)
VALUES ($1, $2, $3, $17, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)
ON CONFLICT (utc_day) DO UPDATE SET
  status = EXCLUDED.status, reason = EXCLUDED.reason,
  attempts = GREATEST(cosmos_skill_days.attempts + 1, EXCLUDED.attempts),
  attempted_at = EXCLUDED.attempted_at, cycles = EXCLUDED.cycles,
  cycles_unreadable = EXCLUDED.cycles_unreadable, n = EXCLUDED.n,
  model_bias_m = EXCLUDED.model_bias_m, model_rmse_m = EXCLUDED.model_rmse_m,
  model_sd_m = EXCLUDED.model_sd_m, model_p95_m = EXCLUDED.model_p95_m,
  tide_bias_m = EXCLUDED.tide_bias_m, tide_rmse_m = EXCLUDED.tide_rmse_m,
  tide_sd_m = EXCLUDED.tide_sd_m, tide_p95_m = EXCLUDED.tide_p95_m,
  by_lead = EXCLUDED.by_lead
"""
_COUNT_ATTEMPT = """
UPDATE cosmos_skill_days SET attempts = GREATEST(attempts + 1, $3), attempted_at = $2
WHERE utc_day = $1
"""
_TEXT_MAX = 300
_LOCK_STORED = """
SELECT status, cycles, COALESCE(n, 0) AS pairs,
  (SELECT count(*) FROM cosmos_skill_gauges AS g
   WHERE g.utc_day = d.utc_day AND g.status = 'ok') AS gauges_scored
FROM cosmos_skill_days AS d WHERE utc_day = $1 FOR UPDATE
"""
_INSERT_GAUGE = """
INSERT INTO cosmos_skill_gauges (
  utc_day, station, station_name, status, reason, n,
  model_bias_m, model_rmse_m, model_sd_m, model_p95_m,
  tide_bias_m, tide_rmse_m, tide_sd_m, tide_p95_m)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
"""
_SELECT_DAYS = """
SELECT utc_day, status, reason, attempts, attempted_at, cycles, cycles_unreadable, n,
  model_bias_m, model_rmse_m, model_sd_m, model_p95_m,
  tide_bias_m, tide_rmse_m, tide_sd_m, tide_p95_m, by_lead
FROM cosmos_skill_days WHERE utc_day BETWEEN $1 AND $2 ORDER BY utc_day DESC
"""
_SELECT_GAUGES = """
SELECT utc_day, station, station_name, status, reason, n,
  model_bias_m, model_rmse_m, model_sd_m, model_p95_m,
  tide_bias_m, tide_rmse_m, tide_sd_m, tide_p95_m
FROM cosmos_skill_gauges
WHERE utc_day BETWEEN $1 AND $2 AND ($3::text IS NULL OR station = $3)
ORDER BY utc_day DESC, station
"""


def score_columns(scores: PairScores | None) -> tuple[float | int | None, ...]:
    """Return a score as the nine columns n, model bias, rmse, sd, p95, then the tide's.

    Args:
        scores: The scores, or None for a result that has none.

    Returns:
        Nine values, all None for None, so a missing score is never stored as zero.
    """
    if scores is None:
        return (None,) * 9
    m, t = scores.model, scores.tide
    return (scores.n, m.bias, m.rmse, m.sd, m.p95, t.bias, t.rmse, t.sd, t.p95)


def lead_json(bands: Sequence[LeadBand]) -> list[dict[str, Any]]:
    """Return the lead-time bands as JSON-ready dicts, with null scores for an empty band.

    Args:
        bands: The bands of one day.

    Returns:
        One dict per band, with `low_h`, `high_h`, `n`, and `model` and `tide` statistics.
    """
    out: list[dict[str, Any]] = []
    for band in bands:
        entry: dict[str, Any] = {"low_h": band.low_h, "high_h": band.high_h, "n": 0}
        entry["model"] = entry["tide"] = None
        if band.scores is not None:
            s = band.scores
            entry["n"] = s.n
            entry["model"] = vars(s.model).copy()
            entry["tide"] = vars(s.tide).copy()
        out.append(entry)
    return out


async def day_states(pool: asyncpg.Pool, days: Sequence[date]) -> dict[date, DayState]:
    """Return what is recorded for each of `days` that has a row.

    Args:
        pool: The database pool.
        days: The days to look up.

    Returns:
        A state per attempted day.
    """
    rows = await pool.fetch(
        "SELECT utc_day, status, attempts, attempted_at FROM cosmos_skill_days "
        "WHERE utc_day = ANY($1::date[])",
        list(days),
    )
    return {r["utc_day"]: DayState(r["status"], r["attempts"], r["attempted_at"]) for r in rows}


async def record_day(
    pool: asyncpg.Pool, result: DayResult, now: datetime, attempt: int = 1
) -> None:
    """Write a day's result and its gauges in one transaction, replacing an earlier attempt.

    An earlier result that ranks higher (`result_rank`: the status, then the pairs, the gauges
    scored, and the cycles read) is kept, and only the attempt is counted.

    Args:
        pool: The database pool.
        result: The day's result.
        now: The time of this attempt.
        attempt: The attempt's number, which counts earlier ones that could not be recorded.
    """
    async with pool.acquire() as conn, conn.transaction():
        old = await conn.fetchrow(_LOCK_STORED, result.utc_day)
        if old is not None and _rank(result) < result_rank(
            old["status"], old["gauges_scored"], old["cycles"], old["pairs"]
        ):
            _ = await conn.execute(_COUNT_ATTEMPT, result.utc_day, now, attempt)
            return
        await conn.execute(
            _UPSERT_DAY,
            result.utc_day,
            result.status,
            _text(result.reason),
            now,
            result.cycles,
            result.cycles_unreadable,
            *score_columns(result.overall),
            lead_json(result.by_lead),
            attempt,
        )
        await conn.execute("DELETE FROM cosmos_skill_gauges WHERE utc_day = $1", result.utc_day)
        await conn.executemany(
            _INSERT_GAUGE, [_gauge_row(result.utc_day, g) for g in result.gauges]
        )


def _rank(result: DayResult) -> tuple[int, ...]:
    scored = sum(1 for g in result.gauges if g.status == GAUGE_OK)
    pairs = 0 if result.overall is None else result.overall.n
    return result_rank(result.status, scored, result.cycles, pairs)


def _text(value: str | None) -> str | None:
    """Return text from outside as Postgres takes it: at most 300 printable characters.

    A NUL or half of a surrogate pair would make the whole write fail, on each try.
    """
    if value is None:
        return None
    return "".join(c if c.isprintable() else " " for c in value[:_TEXT_MAX])


def _gauge_row(day: date, gauge: GaugeResult) -> tuple[Any, ...]:
    return (
        day,
        gauge.station,
        _text(gauge.station_name),
        gauge.status,
        _text(gauge.reason),
        *score_columns(gauge.scores),
    )


async def list_days(pool: asyncpg.Pool, since: date, until: date) -> list[dict[str, Any]]:
    """Return the day rows from `since` to `until` inclusive, newest first.

    Args:
        pool: The database pool.
        since: First day.
        until: Last day.

    Returns:
        One dict per day.
    """
    return [dict(r) for r in await pool.fetch(_SELECT_DAYS, since, until)]


async def list_gauges(
    pool: asyncpg.Pool, since: date, until: date, station: str | None
) -> list[dict[str, Any]]:
    """Return the gauge rows from `since` to `until` inclusive, newest day first.

    Args:
        pool: The database pool.
        since: First day.
        until: Last day.
        station: Only this CO-OPS station id, or None for all.

    Returns:
        One dict per gauge per day.
    """
    return [dict(r) for r in await pool.fetch(_SELECT_GAUGES, since, until, station)]

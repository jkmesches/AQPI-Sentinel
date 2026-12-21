"""CoSMoS forecast skill scores, read-only.

One row per UTC day of cycles and one per gauge per day, written by the daily task in
`backend/cosmos_skill/`. Errors are forecast (or tide prediction) minus NOAA's observation, in
meters. A day or gauge that could not be scored has a `status` and a `reason` and null scores,
never zeros.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from ... import config
from ...cosmos_skill.store import list_days, list_gauges

router = APIRouter(prefix="/api/cosmos/skill")

_MAX_DAYS = 366
_STATION_RE = re.compile(r"^\d{4,10}$")
_STATS = ("bias", "rmse", "sd", "p95")


def _stats(row: dict[str, Any], prefix: str) -> dict[str, float] | None:
    values = {s: row[f"{prefix}_{s}_m"] for s in _STATS}
    return None if values["bias"] is None else values


def _scores(row: dict[str, Any]) -> dict[str, Any] | None:
    """Return {n, model, tide} for a row, or None when the row has no scores."""
    if row["n"] is None:
        return None
    return {"n": row["n"], "model": _stats(row, "model"), "tide": _stats(row, "tide")}


def _ser_gauge(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "station": row["station"],
        "name": row["station_name"],
        "status": row["status"],
        "reason": row["reason"],
        "scores": _scores(row),
    }


def _ser_day(row: dict[str, Any], gauges: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "day": row["utc_day"].isoformat(),
        "status": row["status"],
        "reason": row["reason"],
        "attempts": row["attempts"],
        "attempted_at": row["attempted_at"].isoformat(),
        "cycles": row["cycles"],
        "cycles_unreadable": row["cycles_unreadable"],
        "overall": _scores(row),
        "by_lead": row["by_lead"],
        "gauges": [_ser_gauge(g) for g in gauges],
    }


def _group(days: list[dict[str, Any]], gauges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_day: dict[date, list[dict[str, Any]]] = {}
    for g in gauges:
        by_day.setdefault(g["utc_day"], []).append(g)
    return [_ser_day(d, by_day.get(d["utc_day"], [])) for d in days]


def _parse_day(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise HTTPException(400, f"bad date: {text!r}, expected YYYY-MM-DD") from None


@router.get("")
async def skill_days(
    request: Request, days: int = 14, station: str | None = None, until: str | None = None
) -> dict[str, Any]:
    """The newest days' scores, newest first.

    Args:
        request: The request.
        days: How many days to list, 1 to 366, ending at `until`.
        station: Only this CO-OPS station id in each day's gauges.
        until: The last UTC day, YYYY-MM-DD. Defaults to today.

    Returns:
        `enabled` (false on a deployment without CoSMoS), `units`, and the days.
    """
    if not 1 <= days <= _MAX_DAYS:
        raise HTTPException(400, f"days must be between 1 and {_MAX_DAYS}")
    if station is not None and _STATION_RE.match(station) is None:
        raise HTTPException(400, "station must be a CO-OPS station id (digits only)")
    last = _parse_day(until) if until else datetime.now(timezone.utc).date()
    try:
        until_day, since = last, last - timedelta(days=days - 1)
    except OverflowError:
        raise HTTPException(400, "until is too early for that many days") from None
    if not config.COSMOS_SKILL_ENABLED:
        return {"enabled": False, "units": "m", "days": []}
    pool = request.app.state.store.pool
    rows = await list_days(pool, since, until_day)
    gauges = await list_gauges(pool, since, until_day, station)
    return {"enabled": True, "units": "m", "days": _group(rows, gauges)}


@router.get("/{day}")
async def skill_day(request: Request, day: str) -> dict[str, Any]:
    """One UTC day's scores with every gauge.

    Args:
        request: The request.
        day: The UTC day, YYYY-MM-DD.

    Returns:
        The day, in the shape of the list's entries.
    """
    when = _parse_day(day)
    pool = request.app.state.store.pool
    rows = await list_days(pool, when, when)
    if not rows:
        raise HTTPException(404, f"no skill score recorded for {when.isoformat()}")
    return _group(rows, await list_gauges(pool, when, when, None))[0]

"""Score one UTC day of CoSMoS cycles, and decide which days are due.

`score_day` is the use case: it reads the day's station files and NOAA's observations through
two small ports and returns a `DayResult`. It never returns a score it did not compute. A
gauge or a day that cannot be scored carries a status and a reason and no numbers.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Final, Protocol

import numpy as np

from .coops import CoopsError, CoopsReply
from .his import CycleFile, HisFileError
from .scoring import (
    LeadBand,
    PairBlock,
    PairScores,
    join_blocks,
    pair_cycle,
    score_block,
    score_by_lead,
)

log = logging.getLogger(__name__)

DAY_OK: Final = "ok"
DAY_PARTIAL: Final = "partial"
DAY_MISSING: Final = "missing"
DAY_FAILED: Final = "failed"
RETRIABLE_DAY: Final = (DAY_PARTIAL, DAY_MISSING, DAY_FAILED)
_STATUS_RANK: Final = {DAY_FAILED: 0, DAY_MISSING: 1, DAY_PARTIAL: 2, DAY_OK: 3}
GAUGE_OK: Final = "ok"
GAUGE_NO_NAVD88: Final = "no_navd88"
GAUGE_NO_DATA: Final = "no_data"
GAUGE_NO_PAIRS: Final = "no_pairs"
GAUGE_FAILED: Final = "failed"
_REASON_MAX: Final = 300
# NOAA is asked for one value each 6 minutes, on the hour.
_OBSERVED_EVERY_MIN: Final = 6
# A gauge scored on a smaller share of the forecast minutes NOAA could have observed leaves its
# day partial. Of 49 gauge-days from 2026-11-22 to 11-28, 42 had all of them, and the 7 of the
# last day, fetched before its forecasts had ended, had 75%.
MIN_COVERAGE: Final = 0.5


class ArchiveUnavailableError(RuntimeError):
    """The station-file archive cannot be reached: not mounted, hung, or failing reads."""


class StationFiles(Protocol):
    """The archive of station files."""

    async def list_cycles(self, day: date) -> list[str]:
        """Return the cycles `YYYYMMDD_HHMM` of a UTC day that have a file, oldest first.

        Raises:
            ArchiveUnavailableError: When the archive cannot be listed.
        """
        ...

    async def read(self, cycle: str) -> CycleFile:
        """Return one cycle's file.

        Raises:
            HisFileError: When the file is missing, truncated or malformed.
            ArchiveUnavailableError: When the archive hangs.
        """
        ...


class Observations(Protocol):
    """NOAA's observed water level and tide predictions."""

    async def fetch(self, station: str, product: str, begin: date, end: date) -> CoopsReply:
        """Return a station's series for a range of UTC days.

        Raises:
            CoopsError: When NOAA cannot be reached or sends a damaged reply.
        """
        ...

    async def forget(self, station: str, begin: date, end: date) -> None:
        """Drop any kept series of a station and range, so the next fetch asks NOAA again."""
        ...


@dataclass(frozen=True)
class GaugeResult:
    """One gauge's verdict for the day, with scores only when its status is "ok".

    An "ok" gauge carries a reason when its observations fell short of `MIN_COVERAGE`.
    """

    station: str
    station_name: str | None
    status: str
    reason: str | None
    scores: PairScores | None


@dataclass(frozen=True)
class DayResult:
    """One UTC day's verdict, with the pooled scores and each gauge's."""

    utc_day: date
    status: str
    reason: str | None
    cycles: int
    cycles_unreadable: int
    overall: PairScores | None
    by_lead: tuple[LeadBand, ...]
    gauges: tuple[GaugeResult, ...]


@dataclass(frozen=True)
class DayState:
    """What the database holds about a day already attempted."""

    status: str
    attempts: int
    attempted_at: datetime


@dataclass(frozen=True)
class Schedule:
    """When a day is first tried and how often an open one is tried again.

    Attributes:
        hour_utc: The first try opens at this hour of the next UTC day.
        lookback_days: How many days before today are looked at, at least 1.
        max_attempts: Tries per day in all.
        retry_gap_s: Seconds from the first try to the second. The gap doubles after each try.
    """

    hour_utc: int
    lookback_days: int
    max_attempts: int
    retry_gap_s: float


def days_to_run(now: datetime, states: Mapping[date, DayState], schedule: Schedule) -> list[date]:
    """List the days to score now, newest first.

    A day never attempted is due from `schedule.hour_utc` on the following UTC day. A day whose
    last attempt was not "ok" is due again once its retry gap has passed and fewer than
    `max_attempts` were made.

    Args:
        now: The current time, with a zone.
        states: The recorded state of each attempted day.
        schedule: The hour, look-back and retry limits.

    Returns:
        The days to score, within the last `lookback_days` days before today.

    Raises:
        ValueError: For a naive `now` or a look-back below 1.
    """
    if now.tzinfo is None:
        raise ValueError("now must carry a time zone")
    if schedule.lookback_days < 1:
        raise ValueError(f"lookback_days must be at least 1, got {schedule.lookback_days}")
    now_utc = now.astimezone(UTC)
    today = now_utc.date()
    due: list[date] = []
    for back in range(1, schedule.lookback_days + 1):
        day = today - timedelta(days=back)
        state = states.get(day)
        if state is None:
            opens = datetime.combine(day + timedelta(days=1), time(schedule.hour_utc), UTC)
            if now_utc >= opens:
                due.append(day)
        elif _retry_due(state, now_utc, schedule):
            due.append(day)
    return due


def _retry_due(state: DayState, now: datetime, schedule: Schedule) -> bool:
    """Return True when a day's last attempt left it open and its retry is allowed."""
    if state.status not in RETRIABLE_DAY or state.attempts >= schedule.max_attempts:
        return False
    gap_s = schedule.retry_gap_s * 2 ** max(state.attempts - 1, 0)
    waited_s = (now - state.attempted_at).total_seconds()
    # A clock that ran ahead leaves a stamp in the future. Waiting for it could outlast the
    # look-back.
    return waited_s < 0 or waited_s >= gap_s


def result_rank(status: str, gauges_scored: int, cycles: int, pairs: int) -> tuple[int, ...]:
    """Rank a day's result, so a retry never replaces a fuller one.

    Args:
        status: The day's status.
        gauges_scored: Gauges with the status "ok".
        cycles: Station files read.
        pairs: Pairs behind the pooled scores, 0 for none.

    Returns:
        A tuple that compares higher for the better result.
    """
    # Pairs first: one cycle at seven gauges is a thinner score than 23 cycles at six.
    return (_STATUS_RANK[status], pairs, gauges_scored, cycles)


async def score_day(
    day: date,
    files: StationFiles,
    observations: Observations,
    gauges: Sequence[str],
    min_cycles: int = 1,
) -> DayResult:
    """Score the cycles of one UTC day at each gauge.

    Args:
        day: The UTC day whose cycles are scored.
        files: The station-file archive.
        observations: NOAA's observations and predictions.
        gauges: The CO-OPS station ids to score, at least one.
        min_cycles: Fewer cycles than this read makes the day "partial", since the archiver may
            still be copying.

    Returns:
        The day's result. A day with no station files is "missing", one with no gauge scored is
        "failed", one scored with something left out is "partial", else "ok".

    Raises:
        ValueError: For no gauges.
    """
    if not gauges:
        raise ValueError("no gauges to score")
    try:
        cycles = await files.list_cycles(day)
    except ArchiveUnavailableError as err:
        return _empty(day, DAY_FAILED, f"station files unavailable: {err}")
    if not cycles:
        return _empty(day, DAY_MISSING, f"no station files for {day.isoformat()}")
    try:
        loaded, unreadable = await _load(files, cycles)
    except ArchiveUnavailableError as err:
        return _empty(day, DAY_FAILED, f"station files unavailable: {err}")
    if not loaded:
        return _empty(
            day,
            DAY_FAILED,
            f"no station file could be read ({_names(unreadable)})",
            cycles_unreadable=len(unreadable),
        )
    last = datetime.fromtimestamp(max(int(f.minutes[-1]) for f in loaded) * 60, UTC).date()
    results: list[GaugeResult] = []
    blocks: list[PairBlock] = []
    for station in gauges:
        result, block = await _score_gauge(station, loaded, observations, day, max(day, last))
        results.append(result)
        blocks.append(block)
    pooled = join_blocks(blocks)
    status, reason = _verdict(results, unreadable, len(loaded), min_cycles)
    return DayResult(
        utc_day=day,
        status=status,
        reason=reason,
        cycles=len(loaded),
        cycles_unreadable=len(unreadable),
        overall=score_block(pooled),
        by_lead=tuple(score_by_lead(pooled)),
        gauges=tuple(results),
    )


def _empty(day: date, status: str, reason: str, cycles_unreadable: int = 0) -> DayResult:
    return DayResult(day, status, reason[:_REASON_MAX], 0, cycles_unreadable, None, (), ())


def _names(cycles: Sequence[str]) -> str:
    shown = ", ".join(cycles[:4])
    return shown + (f" and {len(cycles) - 4} more" if len(cycles) > 4 else "")


async def _load(files: StationFiles, cycles: Sequence[str]) -> tuple[list[CycleFile], list[str]]:
    """Read each cycle's file. An unreadable one is set aside, a hung archive stops the day."""
    loaded: list[CycleFile] = []
    unreadable: list[str] = []
    for cycle in cycles:
        try:
            loaded.append(await files.read(cycle))
        except HisFileError as err:
            log.warning("cosmos skill: %s", err)
            unreadable.append(cycle)
    return loaded, unreadable


async def _score_gauge(
    station: str, loaded: Sequence[CycleFile], observations: Observations, begin: date, end: date
) -> tuple[GaugeResult, PairBlock]:
    """Fetch a gauge's observations and score its pairs across the cycles."""
    none = join_blocks([])
    try:
        wl = await observations.fetch(station, "water_level", begin, end)
        pred = await observations.fetch(station, "predictions", begin, end)
    except CoopsError as err:
        return GaugeResult(station, None, GAUGE_FAILED, str(err)[:_REASON_MAX], None), none
    name = wl.station_name or pred.station_name
    missing = next((r for r in (wl, pred) if r.datum_missing), None)
    if missing is not None:
        why = (missing.error or "")[:_REASON_MAX]
        return GaugeResult(station, name, GAUGE_NO_NAVD88, why, None), none
    empty = next((r for r in (wl, pred) if r.series.minutes.size == 0), None)
    if empty is not None:
        why = empty.error or "NOAA sent no values"
        return GaugeResult(station, name, GAUGE_NO_DATA, why[:_REASON_MAX], None), none
    column_name = f"coops_{station}"
    blocks: list[PairBlock] = []
    possible = 0
    for file in loaded:
        column = file.column(column_name)
        if column is not None:
            level = file.level[:, column]
            possible += int(
                np.count_nonzero(np.isfinite(level) & (file.minutes % _OBSERVED_EVERY_MIN == 0))
            )
            blocks.append(
                pair_cycle(file.cycle_minute, file.minutes, level, wl.series, pred.series)
            )
    block = join_blocks(blocks)
    short = block.size < MIN_COVERAGE * possible
    if short:
        await observations.forget(station, begin, end)
    scores = score_block(block)
    if scores is None:
        return GaugeResult(
            station, name, GAUGE_NO_PAIRS, "no forecast value met an observation", None
        ), none
    why_short = f"only {block.size} of {possible} forecast values had observations"
    return GaugeResult(station, name, GAUGE_OK, why_short if short else None, scores), block


def _verdict(
    results: Sequence[GaugeResult], unreadable: Sequence[str], cycles: int, min_cycles: int
) -> tuple[str, str | None]:
    """Return the day's status and reason from the gauges' results and the files read.

    A configured gauge that NOAA has no NAVD88 data for counts as a problem, since the gauges
    are chosen for having it.
    """
    if not any(r.status == GAUGE_OK for r in results):
        detail = "; ".join(f"{r.station} {r.status}" for r in results)
        return DAY_FAILED, f"no gauge could be scored: {detail}"[:_REASON_MAX]
    problems = [f"{r.station} {r.status}" for r in results if r.status != GAUGE_OK]
    problems += [f"{r.station} {r.reason}" for r in results if r.status == GAUGE_OK and r.reason]
    if unreadable:
        problems.append(f"unreadable files {_names(unreadable)}")
    if cycles < min_cycles:
        problems.append(f"only {cycles} cycles read, expected at least {min_cycles}")
    if problems:
        return DAY_PARTIAL, "; ".join(problems)[:_REASON_MAX]
    return DAY_OK, None

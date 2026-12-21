"""The background task that scores each finished UTC day once a day.

It checks every `tick_s` seconds which of the last few days are due (never scored, or open and
past their retry gap), scores them, and records the result. What was attempted lives in
Postgres, so a restart carries on where the last run stopped. A failure of any kind is recorded
against its day or logged here and never reaches the scheduler's checks or the API.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import asyncpg
import httpx

from .coops import CoopsClient, CoopsConfig
from .his import describe_error
from .job import (
    DAY_FAILED,
    DayResult,
    DayState,
    Observations,
    Schedule,
    StationFiles,
    days_to_run,
    score_day,
)
from .store import day_states, record_day

log = logging.getLogger(__name__)

Clock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Ports:
    """The two outside sources a day is scored from."""

    files: StationFiles
    observations: Observations


@dataclass(frozen=True)
class TaskSettings:
    """What the task scores and when.

    Attributes:
        gauges: The CO-OPS station ids to score.
        schedule: When days are due and how often an open one is retried.
        tick_s: Seconds between looks at what is due, above 0.
        day_timeout_s: Seconds one day's scoring may take in all, above 0.
        min_cycles: Fewer station files than this read makes a day "partial".
        db_timeout_s: Seconds one look-up or write in Postgres may take, above 0.
    """

    gauges: tuple[str, ...]
    schedule: Schedule
    tick_s: float
    day_timeout_s: float
    min_cycles: int = 1
    db_timeout_s: float = 30.0


class CosmosSkillTask:
    """Scores the due days on a timer.

    Args:
        pool: The database pool.
        ports: The station-file archive and NOAA.
        settings: The gauges, schedule and time limits.
        clock: The current time with a zone, replaceable in tests.
        http: A client to close with the task, if the task owns one.

    Raises:
        ValueError: For a tick or timeout of 0 or less, or no gauges.
    """

    def __init__(
        self,
        pool: asyncpg.Pool,
        ports: Ports,
        settings: TaskSettings,
        clock: Clock = _utc_now,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        shortest = min(settings.tick_s, settings.day_timeout_s, settings.db_timeout_s)
        if shortest <= 0 or not settings.gauges:
            raise ValueError("the tick and timeouts must be above 0, with at least one gauge")
        self._pool = pool
        self._files = ports.files
        self._observations = ports.observations
        self._settings = settings
        self._clock = clock
        self._http = http
        self._task: asyncio.Task[None] | None = None
        # Attempts whose result could not be written. Without them the day would look untried
        # and be scored again on each tick.
        self._unrecorded: dict[date, DayState] = {}

    async def start(self) -> None:
        """Start the timer. Starting twice does nothing."""
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="cosmos-skill")
            log.info(
                "cosmos skill: armed for %02d:00 UTC, %d gauges",
                self._settings.schedule.hour_utc,
                len(self._settings.gauges),
            )

    async def stop(self) -> None:
        """Stop the timer and close the HTTP client. Safe to call twice."""
        task, self._task = self._task, None
        if task is not None:
            _ = task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self._http is not None:
            http, self._http = self._http, None
            try:
                await http.aclose()
            except Exception:
                log.exception("cosmos skill: closing the HTTP client failed")

    async def run_due(self) -> list[date]:
        """Score each day that is due now and record it.

        Returns:
            The days attempted, newest first.
        """
        now = self._clock()
        today = now.astimezone(UTC).date()
        schedule = self._settings.schedule
        window = [today - timedelta(days=k) for k in range(1, schedule.lookback_days + 1)]
        async with asyncio.timeout(self._settings.db_timeout_s):
            states = await day_states(self._pool, window)
        self._unrecorded = {d: s for d, s in self._unrecorded.items() if d in window}
        states.update(self._unrecorded)
        due = days_to_run(now, states, schedule)
        for day in due:
            result = await self._score(day)
            tried = states[day].attempts if day in states else 0
            await self._record(result, tried + 1)
        return due

    async def _score(self, day: date) -> DayResult:
        """Score one day, turning any failure into a "failed" result."""
        try:
            async with asyncio.timeout(self._settings.day_timeout_s):
                result = await score_day(
                    day,
                    self._files,
                    self._observations,
                    self._settings.gauges,
                    self._settings.min_cycles,
                )
        except TimeoutError:
            result = _failed(day, f"scoring took longer than {self._settings.day_timeout_s:g} s")
        except Exception as err:
            log.exception("cosmos skill: scoring %s raised", day)
            result = _failed(day, f"{type(err).__name__}: {describe_error(err)}"[:300])
        log.info("cosmos skill: %s %s (%s)", day, result.status, result.reason or "all gauges")
        return result

    async def _record(self, result: DayResult, attempt: int) -> None:
        """Write a day's result, or remember the attempt when the database does not take it."""
        now = self._clock()
        try:
            async with asyncio.timeout(self._settings.db_timeout_s):
                await record_day(self._pool, result, now, attempt)
        except Exception:
            log.exception("cosmos skill: could not record %s", result.utc_day)
            # "failed" whatever the scores were, so the day is tried again.
            self._unrecorded[result.utc_day] = DayState(DAY_FAILED, attempt, now)
        else:
            _ = self._unrecorded.pop(result.utc_day, None)

    async def _loop(self) -> None:
        while True:  # service loop
            try:
                _ = await self.run_due()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("cosmos skill: tick failed")
            await asyncio.sleep(self._settings.tick_s)


def _failed(day: date, reason: str) -> DayResult:
    return DayResult(day, DAY_FAILED, reason, 0, 0, None, (), ())


def build_task(pool: asyncpg.Pool, data_dir: Path, root: Path) -> CosmosSkillTask:
    """Build the task from `backend.config`.

    Args:
        pool: The database pool.
        data_dir: The folder holding Sentinel's runtime data, where the CO-OPS cache goes.
        root: The main archive web-files root (`SETTINGS.backend_root`).

    Returns:
        A task that has not been started. It owns an HTTP client that `stop` closes.
    """
    from .. import config as cfg  # noqa: PLC0415  # read at build time, after dotenv is loaded
    from .k2 import K2StationFiles  # noqa: PLC0415  # imported with the task's other adapters

    coops_config = CoopsConfig(
        url=cfg.COOPS_API_URL,
        attempts=cfg.COOPS_ATTEMPTS,
        backoff_s=cfg.COOPS_BACKOFF_S,
        request_timeout_s=cfg.COOPS_REQUEST_TIMEOUT_S,
        pace_s=cfg.COOPS_PACE_S,
        max_abs_m=cfg.COSMOS_SKILL_MAX_ABS_M,
    )
    files = K2StationFiles(
        root.joinpath(*cfg.COSMOS_HIS_REL),
        cfg.COSMOS_SKILL_FILE_TIMEOUT_S,
        cfg.COSMOS_SKILL_MAX_ABS_M,
    )
    http = httpx.AsyncClient(
        timeout=httpx.Timeout(cfg.COOPS_READ_TIMEOUT_S, connect=cfg.COOPS_CONNECT_TIMEOUT_S),
        headers={"User-Agent": "aqpi-sentinel cosmos-skill"},
    )
    coops = CoopsClient(http, data_dir.joinpath(*cfg.COSMOS_SKILL_CACHE_REL), coops_config)
    schedule = Schedule(
        hour_utc=cfg.COSMOS_SKILL_HOUR_UTC,
        lookback_days=cfg.COSMOS_SKILL_LOOKBACK_DAYS,
        max_attempts=cfg.COSMOS_SKILL_MAX_ATTEMPTS,
        retry_gap_s=cfg.COSMOS_SKILL_RETRY_GAP_S,
    )
    settings = TaskSettings(
        gauges=tuple(cfg.COSMOS_SKILL_GAUGES),
        schedule=schedule,
        tick_s=cfg.COSMOS_SKILL_TICK_S,
        day_timeout_s=cfg.COSMOS_SKILL_DAY_TIMEOUT_S,
        min_cycles=cfg.COSMOS_SKILL_MIN_CYCLES,
        db_timeout_s=cfg.COSMOS_SKILL_DB_TIMEOUT_S,
    )
    return CosmosSkillTask(pool, Ports(files, coops), settings, http=http)

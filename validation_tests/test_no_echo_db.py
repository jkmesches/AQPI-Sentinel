"""The echo checks' stored state and alarms, against a real Postgres and the real alarm engine.

Run with a database that Sentinel may create its tables in:

    SENTINEL_TEST_DB_URL=postgresql://... python -m pytest validation_tests/test_no_echo_db.py

Without the variable the tests are skipped. Rows go in under targets that start with `zz-echo`,
which are deleted afterward.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta

import pytest
from no_echo_support import ROOT

import backend.checks  # noqa: F401  registers the checks first, avoiding a circular import
from backend.alarms.engine import AlarmEngine
from backend.checks.base import CheckResult, Status, utcnow
from backend.checks.layer3_echo import _STATE_SQL, UNDECIDED, on_trial
from backend.db.store import Store
from backend.no_echo import tracker

DSN = os.environ.get("SENTINEL_TEST_DB_URL", "")
pytestmark = pytest.mark.skipif(not DSN, reason="SENTINEL_TEST_DB_URL is not set")
CHECK_ID = "layer3.echo.XSWR"
NOW = utcnow()


def with_store(scenario: Callable[[Store, str], Awaitable[None]]) -> None:
    """Run `scenario(store, target)` on a fresh target, and delete its rows."""

    async def main() -> None:
        store, target = Store(DSN), f"zz-echo-{uuid.uuid4().hex[:8]}"
        await asyncio.wait_for(store.connect(), 30)
        pool = store.pool
        assert pool is not None
        try:
            _ = await pool.execute((ROOT / "backend/db/schema.sql").read_text())
            await scenario(store, target)
        finally:
            for table in ("alarms", "check_runs", "metric_samples"):
                _ = await pool.execute(f"DELETE FROM {table} WHERE target = $1", target)  # noqa: S608  fixed names
            await store.close()

    asyncio.run(main())


def result(target: str, status: Status, minutes_ago: float, **payload: object) -> CheckResult:
    """One run of the check, some minutes ago."""
    at = NOW - timedelta(minutes=minutes_ago)
    return CheckResult(CHECK_ID, target, "LB3", status, at, at, "summary", dict(payload))


async def alarms(store: Store, target: str) -> list[bool]:
    """Whether each of the target's alarms is still open, oldest first."""
    assert store.pool is not None
    found = await store.pool.fetch(
        "SELECT closed_at FROM alarms WHERE target = $1 ORDER BY opened_at", target
    )
    return [row["closed_at"] is None for row in found]


async def play(store: Store, engine: AlarmEngine, *runs: CheckResult) -> None:
    """Store and evaluate runs as the scheduler does."""
    for run in runs:
        await store.write_check_run(run)
        await engine.evaluate(run)


def test_a_check_on_trial_opens_no_alarm() -> None:
    async def scenario(store: Store, target: str) -> None:
        engine = AlarmEngine(store)
        runs = [on_trial(result(target, "warn", 60 - 5 * i)) for i in range(12)]
        await play(store, engine, *runs)
        assert await alarms(store, target) == []

    with_store(scenario)


def test_the_engine_opens_waits_and_closes_once_the_trial_is_over() -> None:
    """The same warnings do open an alarm, which proves the trial is what kept it shut."""

    async def scenario(store: Store, target: str) -> None:
        engine = AlarmEngine(store)
        await play(store, engine, *(result(target, "warn", 60 - 5 * i) for i in range(4)))
        assert await alarms(store, target) == [True]
        # The rain stops, then the check goes back on trial. Neither is a recovery.
        waiting = result(target, "skip", 35, reason=UNDECIDED)
        await play(store, engine, waiting, on_trial(result(target, "pass", 30)))
        assert await alarms(store, target) == [True]
        await play(store, engine, result(target, "pass", 25))
        assert await alarms(store, target) == [False]

    with_store(scenario)


def test_the_newest_stored_state_is_read_back() -> None:
    async def scenario(store: Store, target: str) -> None:
        assert store.pool is not None
        assert await store.pool.fetchval(_STATE_SQL, CHECK_ID, target) is None
        old = tracker.State(judged=NOW - timedelta(hours=1), seeing_run=1)
        new = replace(old, judged=NOW, seeing_run=2)
        for ago, state in ((60, old), (5, new)):
            await store.write_check_run(
                result(target, "skip", ago, state=tracker.dump_state(state))
            )
        # A run that raised has no state, and must not hide the last good one.
        await store.write_check_run(result(target, "error", 1, exception="ValueError"))
        got = await store.pool.fetchval(_STATE_SQL, CHECK_ID, target)
        assert tracker.load_state(got) == new

    with_store(scenario)

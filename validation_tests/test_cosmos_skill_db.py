"""The skill score's SQL and API, against a real Postgres.

Run with a database that Sentinel may create its tables in:

    SENTINEL_TEST_DB_URL=postgresql://... python -m pytest validation_tests/test_cosmos_skill_db.py

Without the variable the tests are skipped. They apply `schema.sql` (twice, to prove it is
idempotent), score a fixture day through the real task, and read results back through the API
routes. Rows go in under days in 2001, and the fixture day's own rows are deleted afterward, so
a test deployment's database can be used.
"""
from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from cosmos_skill_support import (
    GAUGES,
    ROOT,
    TOLERANCE_M,
    FakeNoaa,
    FolderFiles,
    copy_day,
    expected,
    make_client,
    make_k2,
    utc,
)
from fastapi import FastAPI

import backend.checks  # noqa: F401  # registers the checks first, avoiding a circular import
from backend import config
from backend.api.routes import cosmos_skill as routes
from backend.cosmos_skill.job import DayResult, GaugeResult, Schedule
from backend.cosmos_skill.scoring import ErrorStats, LeadBand, PairScores
from backend.cosmos_skill.store import day_states, list_days, list_gauges, record_day
from backend.cosmos_skill.task import CosmosSkillTask, Ports, TaskSettings
from backend.db.store import Store, _init_codecs

DSN = os.environ.get("SENTINEL_TEST_DB_URL", "")
pytestmark = pytest.mark.skipif(not DSN, reason="SENTINEL_TEST_DB_URL is not set")
SCHEDULE = Schedule(hour_utc=22, lookback_days=2, max_attempts=3, retry_gap_s=3600.0)
SCHEMA = ROOT / "backend" / "db" / "schema.sql"
CLEANUP = "DELETE FROM cosmos_skill_days WHERE utc_day BETWEEN $1 AND $2"


def with_store(
    scenario: Callable[[asyncpg.Pool], Awaitable[None]], first: date, last: date
) -> None:
    """Connect to the test database, run `scenario(pool)`, and delete the days `first` to `last`.

    Each test owns its own days, so the tests may run in parallel workers. The schema goes in
    under an advisory lock, because two workers creating a table at once can collide.
    """

    async def main() -> None:
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3, init=_init_codecs)
        try:
            async with pool.acquire() as conn:
                _ = await conn.execute("SELECT pg_advisory_lock(26122101)")
                try:
                    _ = await conn.execute(SCHEMA.read_text())
                finally:
                    _ = await conn.execute("SELECT pg_advisory_unlock(26122101)")
            await scenario(pool)
        finally:
            _ = await pool.execute(CLEANUP, first, last)
            await pool.close()

    asyncio.run(main())


@asynccontextmanager
async def api(pool: asyncpg.Pool, enabled: bool = True) -> AsyncIterator[httpx.AsyncClient]:
    """A client of the skill routes, mounted on an app whose store holds `pool`."""
    app = FastAPI()
    app.include_router(routes.router)
    app.state.store = Store(DSN)
    app.state.store.pool = pool
    previous = config.COSMOS_SKILL_ENABLED
    config.COSMOS_SKILL_ENABLED = enabled
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client
    finally:
        config.COSMOS_SKILL_ENABLED = previous


def scores(n: int, bias: float) -> PairScores:
    return PairScores(n, ErrorStats(bias, 0.3, 0.1, 0.5), ErrorStats(bias / 2, 0.2, 0.1, 0.4))


def result(day: date, status: str = "ok", reason: str | None = None) -> DayResult:
    gauges = (
        GaugeResult("9414290", "San Francisco", "ok", None, scores(100, -0.3)),
        GaugeResult("9414458", None, "no_navd88", "no datum", None),
    )
    return DayResult(day, status, reason, 22, 1, scores(100, -0.3), (), gauges)


def test_the_schema_applies_twice_and_creates_both_tables() -> None:
    async def scenario(pool: asyncpg.Pool) -> None:
        _ = await pool.execute(SCHEMA.read_text())  # the second application, after with_store's
        tables = await pool.fetch(
            "SELECT tablename FROM pg_tables WHERE tablename LIKE 'cosmos_skill%' ORDER BY 1"
        )
        assert [t["tablename"] for t in tables] == ["cosmos_skill_days", "cosmos_skill_gauges"]

    with_store(scenario, date(2001, 1, 5), date(2001, 1, 5))


def test_a_day_and_its_gauges_round_trip_and_a_missing_score_stays_null() -> None:
    day = date(2001, 1, 1)

    async def scenario(pool: asyncpg.Pool) -> None:
        await record_day(pool, result(day), utc(2001, 1, 2, 22))
        (row,) = await list_days(pool, day, day)
        assert (row["status"], row["n"], row["attempts"]) == ("ok", 100, 1)
        assert row["model_bias_m"] == -0.3
        gauges = {g["station"]: g for g in await list_gauges(pool, day, day, None)}
        assert gauges["9414290"]["tide_bias_m"] == pytest.approx(-0.15)
        assert gauges["9414458"]["status"] == "no_navd88"
        assert gauges["9414458"]["n"] is None
        assert gauges["9414458"]["model_rmse_m"] is None  # null, never 0.0
        assert [g["station"] for g in await list_gauges(pool, day, day, "9414290")] == ["9414290"]

    with_store(scenario, day, day)


def test_a_failed_day_is_stored_with_a_reason_and_no_numbers() -> None:
    day = date(2001, 1, 2)

    async def scenario(pool: asyncpg.Pool) -> None:
        failed = DayResult(day, "failed", "K2 did not answer in 60 s", 0, 0, None, (), ())
        await record_day(pool, failed, utc(2001, 1, 2, 22))
        (row,) = await list_days(pool, day, day)
        assert row["status"] == "failed"
        assert row["reason"] == "K2 did not answer in 60 s"
        assert all(row[c] is None for c in ("n", "model_bias_m", "model_rmse_m", "tide_p95_m"))
        assert await list_gauges(pool, day, day, None) == []

    with_store(scenario, day, day)


def test_recording_again_replaces_the_gauges_and_counts_the_attempt() -> None:
    day = date(2001, 1, 3)

    async def scenario(pool: asyncpg.Pool) -> None:
        await record_day(pool, result(day, "partial", "9414458 failed"), utc(2001, 1, 2, 22))
        again = DayResult(day, "ok", None, 23, 0, scores(5, 0.1), (), ())
        await record_day(pool, again, utc(2001, 1, 2, 23))
        (row,) = await list_days(pool, day, day)
        assert (row["status"], row["attempts"], row["n"], row["reason"]) == ("ok", 2, 5, None)
        assert await list_gauges(pool, day, day, None) == []
        state = (await day_states(pool, [day]))[day]
        assert (state.status, state.attempts, state.attempted_at) == ("ok", 2, utc(2001, 1, 2, 23))

    with_store(scenario, day, day)


def test_a_worse_retry_never_replaces_a_better_stored_result() -> None:
    day = date(2001, 1, 6)

    async def scenario(pool: asyncpg.Pool) -> None:
        await record_day(pool, result(day, "partial", "9414458 failed"), utc(2001, 1, 7, 22))
        hung = DayResult(day, "failed", "K2 did not answer in 60 s", 0, 0, None, (), ())
        await record_day(pool, hung, utc(2001, 1, 8, 1))
        (row,) = await list_days(pool, day, day)
        assert (row["status"], row["n"], row["reason"]) == ("partial", 100, "9414458 failed")
        assert len(await list_gauges(pool, day, day, None)) == 2
        assert row["attempts"] == 2  # the attempt still counts toward the limit
        assert row["attempted_at"] == utc(2001, 1, 8, 1)
        await record_day(pool, result(day), utc(2001, 1, 8, 3))  # a good retry takes over
        await record_day(pool, hung, utc(2001, 1, 8, 5))  # and a late bad one cannot undo it
        (final,) = await list_days(pool, day, day)
        assert (final["status"], final["attempts"], final["n"]) == ("ok", 4, 100)

    with_store(scenario, day, day)


def partial(day: date, scored: int, cycles: int, pairs: int) -> DayResult:
    """A partial day with `scored` of the seven gauges scored."""
    gauges = tuple(
        GaugeResult(s, None, "ok", None, scores(10, 0.1))
        if i < scored
        else GaugeResult(s, None, "failed", "NOAA was down", None)
        for i, s in enumerate(GAUGES)
    )
    return DayResult(day, "partial", "some failed", cycles, 0, scores(pairs, 0.1), (), gauges)


@pytest.mark.parametrize(
    ("offset", "retry", "kept"),
    [
        (0, (7, 1, 60), True),  # one cycle at each gauge, against 22 at six
        (1, (6, 22, 699), True),  # fewer pairs
        (2, (5, 22, 700), True),  # fewer gauges
        (3, (6, 21, 700), True),  # fewer station files
        (4, (6, 22, 700), False),  # as full, so the newer one stands
        (5, (2, 3, 701), False),  # more pairs
    ],
)
def test_a_retry_of_the_same_status_replaces_only_a_result_that_is_no_fuller(
    offset: int, retry: tuple[int, int, int], kept: bool
) -> None:
    day = date(2001, 2, 1) + timedelta(days=offset)

    async def scenario(pool: asyncpg.Pool) -> None:
        await record_day(pool, partial(day, 6, 22, 700), utc(2001, 2, 20, 22))
        newer = replace(partial(day, *retry), reason="the retry")
        await record_day(pool, newer, utc(2001, 2, 21))
        (row,) = await list_days(pool, day, day)
        assert row["reason"] == ("some failed" if kept else "the retry")
        stored = await list_gauges(pool, day, day, None)
        scored = sum(1 for g in stored if g["status"] == "ok")
        assert (scored, row["cycles"], row["n"]) == ((6, 22, 700) if kept else retry)
        assert (row["attempts"], row["attempted_at"]) == (2, utc(2001, 2, 21))

    with_store(scenario, day, day)


def test_attempts_that_could_not_be_recorded_count_once_one_can() -> None:
    day = date(2001, 1, 16)

    async def scenario(pool: asyncpg.Pool) -> None:
        for attempt, bad, count in ((4, False, 4), (5, True, 5), (2, True, 6), (9, False, 9)):
            got = (
                DayResult(day, "failed", "x", 0, 0, None, (), ()) if bad else partial(day, 6, 9, 9)
            )
            await record_day(pool, got, utc(2001, 1, 17), attempt)
            (row,) = await list_days(pool, day, day)
            assert (row["status"], row["attempts"]) == ("partial", count)

    with_store(scenario, day, day)


def test_text_that_postgres_refuses_is_cleaned_and_cut() -> None:
    day = date(2001, 1, 18)

    async def scenario(pool: asyncpg.Pool) -> None:
        gauge = GaugeResult("9414290", "San\x00 Fran\ud800cisco", "no_navd88", "y" * 4000, None)
        await record_day(
            pool, DayResult(day, "failed", "a\x00b", 0, 0, None, (), (gauge,)), utc(2001, 1, 19)
        )
        (row,) = await list_days(pool, day, day)
        (stored,) = await list_gauges(pool, day, day, None)
        assert row["reason"] == "a b"
        assert stored["station_name"] == "San  Fran cisco"
        assert stored["reason"] == "y" * 300

    with_store(scenario, day, day)


def test_the_lead_time_bands_are_stored_and_read_back() -> None:
    day = date(2001, 1, 12)

    async def scenario(pool: asyncpg.Pool) -> None:
        bands = (LeadBand(0, 4, scores(5, 0.1)), LeadBand(4, 8, None))
        await record_day(
            pool, DayResult(day, "ok", None, 22, 0, scores(5, 0.1), bands, ()), utc(2001, 1, 13)
        )
        (row,) = await list_days(pool, day, day)
        assert row["by_lead"] == [
            {
                "low_h": 0,
                "high_h": 4,
                "n": 5,
                "model": {"bias": 0.1, "rmse": 0.3, "sd": 0.1, "p95": 0.5},
                "tide": {"bias": 0.05, "rmse": 0.2, "sd": 0.1, "p95": 0.4},
            },
            {"low_h": 4, "high_h": 8, "n": 0, "model": None, "tide": None},
        ]

    with_store(scenario, day, day)


def test_a_day_locked_by_another_session_costs_the_time_limit_and_is_retried(
    tmp_path: Path,
) -> None:
    day = date(2001, 1, 14)

    async def scenario(pool: asyncpg.Pool) -> None:
        await record_day(pool, partial(day, 2, 5, 50), utc(2001, 1, 15, 22))
        now = {"value": utc(2001, 1, 16, 0, 1)}
        one_day = Schedule(hour_utc=22, lookback_days=2, max_attempts=3, retry_gap_s=3600.0)
        settings = TaskSettings(GAUGES, one_day, 900.0, 60.0, db_timeout_s=0.5)
        ports = Ports(FolderFiles(tmp_path), make_client(FakeNoaa(), tmp_path))
        task = CosmosSkillTask(pool, ports, settings, lambda: now["value"])
        async with pool.acquire() as other, other.transaction():
            _ = await other.execute(
                "SELECT 1 FROM cosmos_skill_days WHERE utc_day = $1 FOR UPDATE", day
            )
            async with asyncio.timeout(10):
                assert day in await task.run_due()
                now["value"] = utc(2001, 1, 16, 0, 16)
                assert day not in await task.run_due()
        (row,) = await list_days(pool, day, day)
        assert (row["status"], row["attempts"]) == ("partial", 1)  # the blocked write left nothing
        now["value"] = utc(2001, 1, 16, 2, 2)
        assert day in await task.run_due()
        (row,) = await list_days(pool, day, day)
        assert (row["status"], row["attempts"]) == ("partial", 3)  # the blocked one counts

    with_store(scenario, day, day + timedelta(days=1))


def test_a_status_outside_the_allowed_set_is_refused_by_the_table() -> None:
    day = date(2001, 1, 4)

    async def scenario(pool: asyncpg.Pool) -> None:
        with pytest.raises(asyncpg.CheckViolationError):
            await record_day(pool, result(day, "great"), utc(2001, 1, 2, 22))

    with_store(scenario, day, day)


def test_the_task_scores_a_fixture_day_into_the_database_and_never_twice(tmp_path: Path) -> None:
    async def scenario(pool: asyncpg.Pool) -> None:
        root = tmp_path / "his"
        _ = copy_day("1128", root)
        noaa = FakeNoaa()
        ports = Ports(make_k2(root), make_client(noaa, tmp_path / "cache"))
        now = {"value": utc(2026, 11, 29, 22, 5)}
        task = CosmosSkillTask(
            pool, ports, TaskSettings(GAUGES, SCHEDULE, 900.0, 60.0), lambda: now["value"]
        )
        assert await task.run_due() == [date(2026, 11, 28), date(2026, 11, 27)]
        (row,) = await list_days(pool, date(2026, 11, 28), date(2026, 11, 28))
        assert (row["status"], row["cycles"], row["n"]) == ("ok", 23, 4718)
        want = expected()["20261128"]["overall"]["model"]["bias"]
        assert row["model_bias_m"] == pytest.approx(want, abs=TOLERANCE_M)
        sent = len(noaa.requests)
        now["value"] = utc(2026, 11, 29, 22, 20)
        assert await task.run_due() == []
        assert len(noaa.requests) == sent
        (missing,) = await list_days(pool, date(2026, 11, 27), date(2026, 11, 27))
        assert missing["status"] == "missing"

    with_store(scenario, date(2026, 11, 27), date(2026, 11, 28))


# --- the API -------------------------------------------------------------------------------


def test_the_list_endpoint_returns_days_newest_first_with_gauges() -> None:
    async def scenario(pool: asyncpg.Pool) -> None:
        last = date(2001, 1, 10)
        for back in (1, 2):
            await record_day(pool, result(last - timedelta(days=back)), utc(2001, 1, 11))
        async with api(pool) as client:
            window = {"days": 3, "until": last.isoformat()}
            body: dict[str, Any] = (await client.get("/api/cosmos/skill", params=window)).json()
            assert body["enabled"] is True
            assert body["units"] == "m"
            assert [d["day"] for d in body["days"]] == ["2001-01-09", "2001-01-08"]
            first = body["days"][0]
            assert first["overall"]["n"] == 100
            assert first["overall"]["model"]["bias"] == -0.3
            assert first["gauges"][0]["name"] == "San Francisco"
            assert first["gauges"][1]["scores"] is None
            assert first["gauges"][1]["status"] == "no_navd88"
            one = await client.get("/api/cosmos/skill", params={**window, "station": "9414458"})
            assert [g["station"] for g in one.json()["days"][0]["gauges"]] == ["9414458"]
            short = await client.get("/api/cosmos/skill", params={"days": 1, "until": "2001-01-08"})
            assert [d["day"] for d in short.json()["days"]] == ["2001-01-08"]
            two = await client.get("/api/cosmos/skill", params={"days": 2, "until": "2001-01-10"})
            assert [d["day"] for d in two.json()["days"]] == ["2001-01-09"]  # 09 and 10, no 08

    with_store(scenario, date(2001, 1, 8), date(2001, 1, 10))


def test_the_day_endpoint_returns_one_day_or_404() -> None:
    async def scenario(pool: asyncpg.Pool) -> None:
        await record_day(pool, result(date(2001, 1, 20)), utc(2001, 1, 21))
        async with api(pool) as client:
            found = await client.get("/api/cosmos/skill/2001-01-20")
            assert found.status_code == 200
            assert found.json()["cycles_unreadable"] == 1
            assert (await client.get("/api/cosmos/skill/2001-01-19")).status_code == 404

    with_store(scenario, date(2001, 1, 19), date(2001, 1, 20))


def test_the_api_rejects_bad_parameters_before_touching_the_database() -> None:
    async def scenario() -> None:
        app = FastAPI()
        app.include_router(routes.router)  # no store on app.state: a read would raise
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for path in ("/api/cosmos/skill/2001-13-40", "/api/cosmos/skill/yesterday"):
                assert (await client.get(path)).status_code == 400
            for params in (
                {"days": 0},
                {"days": 400},
                {"station": "abc"},
                {"station": "1; DROP"},
                {"until": "tomorrow"},
                {"until": "0001-01-02", "days": 5},
            ):
                assert (await client.get("/api/cosmos/skill", params=params)).status_code == 400

    asyncio.run(scenario())


def test_the_list_says_it_is_disabled_without_reading_the_database() -> None:
    async def scenario() -> None:
        app = FastAPI()
        app.include_router(routes.router)  # no store on app.state: a read would raise
        previous = config.COSMOS_SKILL_ENABLED
        config.COSMOS_SKILL_ENABLED = False
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                body = (await client.get("/api/cosmos/skill")).json()
        finally:
            config.COSMOS_SKILL_ENABLED = previous
        assert body == {"enabled": False, "units": "m", "days": []}

    asyncio.run(scenario())

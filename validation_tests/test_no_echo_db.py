"""The echo checks' stored state and alarms, against a real Postgres and the real alarm engine.

Run with a database that Sentinel may create its tables in:

    SENTINEL_TEST_DB_URL=postgresql://... python -m pytest validation_tests/test_no_echo_db.py

Without the variable the tests are skipped. Rows go in under targets that start with `zz-echo`,
which are deleted afterward.
"""

from __future__ import annotations

import asyncio
import gzip
import os
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from no_echo_rig import XEBY, XSWR, Rig, odd_picture, scheduler, turn
from no_echo_support import ROOT, blank, frame
from typing_extensions import override

from backend import digest, fs_products
from backend.alarms.engine import AlarmEngine
from backend.alarms.models import AlertsConfig
from backend.checks import layer2_backend_radar as lb2
from backend.checks.base import Check, CheckResult, Status, utcnow
from backend.checks.layer3_echo import _STATE_SQL, UNDECIDED, on_trial
from backend.db.store import Store
from backend.no_echo import tracker
from backend.retention import _export_query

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
                _ = await pool.execute(f"DELETE FROM {table} WHERE target LIKE $1", f"{target}%")  # noqa: S608  fixed names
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


def test_the_daily_report_leaves_out_the_echo_checks() -> None:
    async def scenario(store: Store, target: str) -> None:
        since = NOW - timedelta(minutes=30)
        before = await digest.compute(store.pool, since=since, until=NOW)
        await store.write_check_run(on_trial(result(target, "warn", 10)))
        await store.write_check_run(result(target, "warn", 5))
        assert await digest.compute(store.pool, since=since, until=NOW) == before
        # Another check's skip is counted, so the window does hold these runs.
        other = replace(result(target, "skip", 5), check_id="layer3.input.XSWR")
        await store.write_check_run(other)
        after = await digest.compute(store.pool, since=since, until=NOW)
        assert after["runs"] == before["runs"] + 1
        assert after["excluded"] == before["excluded"] + 1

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


# --- through the scheduler, the engine and the database -------------------


class Down:
    """A pool whose database is gone."""

    async def fetchval(self, *_args: object) -> None:
        raise ConnectionError("down")


class Live:
    """The checks of a rig, run by the scheduler into the alarm engine and Postgres."""

    def __init__(self, store: Store, target: str, *named: str) -> None:
        # With no hold-down, one bad result is enough to open an alarm.
        self.engine = AlarmEngine(store, AlertsConfig(hold_down="0s"))
        self.store, self.target = store, target
        self.targets = {XSWR: target, XEBY: f"{target}-b", "fleet": f"{target}-fleet"}
        self.rig = Rig(named)
        self.checks = self._aimed()

    def _aimed(self) -> dict[str, Check]:
        """The rig's checks, writing under this test's own targets."""
        checks: dict[str, Check] = {**self.rig.checks, "fleet": self.rig.fleet}
        for name, check in checks.items():
            check.target = self.targets[name]
        return checks

    def restart(self, *named: str) -> None:
        """Start a new process, which may have other radars named."""
        self.rig.alerting = frozenset(named)
        self.rig.restart()
        self.checks = self._aimed()

    async def run(self, name: str, pool: object = None) -> CheckResult:
        """One turn of a check."""
        loop = scheduler(self.store, self.engine, pool=pool or self.store.pool)
        return await turn(loop, self.checks[name])

    async def cycle(self, *radars: str, own: bytes | None = None) -> list[CheckResult]:
        """Publish frames in rain for some radars, blank by default, and run them and the group."""
        for radar in radars:
            await self.rig.publish(blank() if own is None else own, radar=radar)
        got = [await self.run(name) for name in (*radars, "fleet")]
        self.rig.step()
        return got

    async def open(self) -> dict[str, list[bool]]:
        """Whether each alarm of each check is still open, for the checks with one."""
        found = {name: await alarms(self.store, t) for name, t in self.targets.items()}
        return {name: flags for name, flags in found.items() if flags}

    async def query(self, sql: str) -> dict[str, dict[str, object]]:
        """Run a query that has a target column, and keep this test's rows by check."""
        assert self.store.pool is not None
        rows = {row["target"]: dict(row) for row in await self.store.pool.fetch(sql)}
        return {name: rows[t] for name, t in self.targets.items() if t in rows}


class Raises(Check):
    """A check with no guard, which shows what the engine does with an error."""

    id = "layer3.echo.XSWR"
    stage = "LB3"

    @override
    async def run(self, ctx: object) -> CheckResult:
        raise MemoryError("injected")


@pytest.fixture(autouse=True)
def _mount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fs_products, "_backend_root", lambda: str(tmp_path))
    monkeypatch.setattr(lb2, "_lb_last_verdict", {})


def test_an_error_result_would_open_an_alarm() -> None:
    """The control for the tests below: without the guard, one exception is an alarm."""

    async def scenario(store: Store, target: str) -> None:
        live = Live(store, target)
        bare = Raises()
        bare.target = target
        live.checks[XSWR] = bare
        assert (await live.run(XSWR)).status == "error"
        assert await live.open() == {XSWR: [True]}

    with_store(scenario)


@pytest.mark.parametrize("fault", ["cHRM", "iCCP", "shared", "on_trial"])
def test_no_fault_on_trial_opens_an_alarm(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    def boom(*_args: object) -> None:
        raise MemoryError("injected")

    async def scenario(store: Store, target: str) -> None:
        live = Live(store, target)
        for name in live.checks:
            await live.run(name)
        with monkeypatch.context() as broken:
            if fault == "shared":
                broken.setattr(tracker, "shared", boom)
            elif fault == "on_trial":
                broken.setattr("backend.checks.layer3_echo.on_trial", boom)
            else:
                live.rig.step()
                picture = odd_picture(fault.encode(), b"," if fault == "cHRM" else b"")
                live.rig.put_kmux(live.rig.now, picture)
            for name in live.checks:
                got = await live.run(name)
                assert (got.status, got.payload["on_trial"]) == ("skip", True)
        assert await live.open() == {}

    with_store(scenario)


def test_a_fault_leaves_a_named_radars_open_alarm_as_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*_args: object) -> None:
        raise MemoryError("injected")

    async def scenario(store: Store, target: str) -> None:
        live = Live(store, target, XSWR)
        for _ in range(14):
            await live.cycle(XSWR)
        assert await live.open() == {XSWR: [True]}
        with monkeypatch.context() as broken:
            broken.setattr(tracker, "shared", boom)
            await live.cycle(XSWR, own=frame())
        assert await live.open() == {XSWR: [True]}
        # The check works again, and two seeing readings end the alarm.
        await live.cycle(XSWR, own=frame())
        assert await live.open() == {XSWR: [False]}

    with_store(scenario)


def test_radars_silent_from_the_same_minute_raise_one_alarm() -> None:
    async def scenario(store: Store, target: str) -> None:
        live = Live(store, target, XSWR, XEBY)
        for _ in range(16):
            await live.cycle(XSWR, XEBY)
        assert await live.open() == {"fleet": [True]}

    with_store(scenario)


def test_the_group_alarm_ends_with_its_last_named_radar() -> None:
    async def scenario(store: Store, target: str) -> None:
        live = Live(store, target, XSWR)
        for _ in range(14):
            await live.cycle(XSWR, XEBY)
        assert await live.open() == {"fleet": [True]}
        # A third radar is silent too when the only named one recovers.
        states = live.rig.watch.states
        live.rig.watch.states = {**states, "XSCR": states[XEBY], XSWR: tracker.State()}
        assert (await live.run("fleet")).status == "pass"
        assert await live.open() == {"fleet": [False]}

    with_store(scenario)


def test_one_reading_after_the_trial_opens_no_alarm() -> None:
    """The storm that opened the alarm on trial was weeks ago."""

    async def scenario(store: Store, target: str) -> None:
        live = Live(store, target)
        for _ in range(14):
            await live.cycle(XSWR, XEBY)
        live.rig.step(timedelta(days=20))
        live.restart(XSWR, XEBY)
        # The group must not speak up in dry weather either, on the old states alone.
        for name in live.checks:
            await live.run(name)
        got = await live.cycle(XSWR, XEBY)
        assert [r.status for r in got] == ["skip"] * 3
        assert got[0].payload["alarm"] is True
        assert await live.open() == {}

    with_store(scenario)


def test_an_open_alarm_waits_for_its_state_after_a_restart() -> None:
    async def scenario(store: Store, target: str) -> None:
        live = Live(store, target, XSWR)
        for _ in range(14):
            await live.cycle(XSWR)
        live.restart(XSWR)
        await live.rig.publish(frame())
        for pool in (Down(), None):
            # The second run reads the state, and one seeing reading still ends nothing.
            assert (await live.run(XSWR, pool)).status == "skip"
            assert await live.open() == {XSWR: [True]}
        await live.cycle(XSWR, own=frame())
        live.rig.step()
        await live.cycle(XSWR, own=frame())
        assert await live.open() == {XSWR: [False]}

    with_store(scenario)


# --- the query in the docs ------------------------------------------------


def documented_query() -> str:
    """The trial's query, as docs/09-radar-no-echo.md gives it."""
    text = (ROOT / "docs/09-radar-no-echo.md").read_text()
    found = re.findall(r"```sql\n(.*?)```", text, re.DOTALL)
    assert len(found) == 1
    return str(found[0])


def test_the_documented_query_counts_a_shared_outage() -> None:
    """Three hours of two silent radars, with the last two of them in alarm."""

    async def scenario(store: Store, target: str) -> None:
        live = Live(store, target)
        for _ in range(36):
            await live.cycle(XSWR, XEBY)
        got = await live.query(documented_query())
        radar = {"judged_h": Decimal("3.0"), "lowest_seeing_pct": None, "failed_runs": 0}
        for name in (XSWR, XEBY):
            assert got[name] == {
                "target": live.targets[name],
                **radar,
                "alarm_h": Decimal("2.0"),
            }
        assert (got["fleet"]["judged_h"], got["fleet"]["alarm_h"]) == (0, Decimal("2.0"))

    with_store(scenario)


def test_the_documented_query_counts_each_set_of_pictures_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*_args: object) -> None:
        raise MemoryError("injected")

    async def scenario(store: Store, target: str) -> None:
        live = Live(store, target)
        for _ in range(6):
            # KMUX publishes nothing newer, so the second run judges the same set again.
            await live.rig.publish(frame())
            await live.run(XSWR)
            live.rig.step(timedelta(minutes=6))
            await live.rig.watch.take(XSWR, live.rig.now, frame())
            again = await live.run(XSWR)
            assert again.payload["verdict"] == "seeing"
            live.rig.step()
        monkeypatch.setattr(tracker, "shared", boom)
        await live.run(XSWR)
        row = (await live.query(documented_query()))[XSWR]
        assert row["judged_h"] == Decimal("0.5")
        assert row["lowest_seeing_pct"] == 100
        assert row["failed_runs"] == 1

    with_store(scenario)


def test_exported_rows_can_join_the_documented_query(tmp_path: Path) -> None:
    """The steps in the docs, on a file in the format the retention sweep writes."""

    async def scenario(store: Store, target: str) -> None:
        assert store.pool is not None
        live = Live(store, target)
        for _ in range(12):
            await live.cycle(XSWR)
        await store.write_check_run(replace(result(target, "pass", 5), check_id="layer2.radar.X"))
        path = tmp_path / "rows.csv.gz"
        columns = (
            "id, check_id, target, stage, status, started_at, finished_at, summary, payload, "
            "artifacts"
        )
        rows = f"SELECT {columns} FROM check_runs WHERE target LIKE $1"  # noqa: S608  fixed names
        assert await _export_query(store.pool, rows, [f"{target}%"], path) == 25
        _ = await store.pool.execute("DELETE FROM check_runs WHERE target LIKE $1", f"{target}%")
        both = "(SELECT * FROM check_runs UNION ALL SELECT * FROM echo_history) AS runs"
        async with store.pool.acquire() as conn:
            _ = await conn.execute("CREATE TEMP TABLE echo_history (LIKE check_runs)")
            with gzip.open(path) as unpacked:
                status = await conn.copy_to_table(
                    "echo_history",
                    source=unpacked,
                    columns=columns.split(", "),
                    format="csv",
                    header=True,
                    where="check_id LIKE 'layer3.echo.%'",
                )
            assert status == "COPY 24"
            found = await conn.fetch(documented_query().replace("FROM check_runs", f"FROM {both}"))
        judged = {row["target"]: row["judged_h"] for row in found}
        assert judged[target] == Decimal("1.0")

    with_store(scenario)

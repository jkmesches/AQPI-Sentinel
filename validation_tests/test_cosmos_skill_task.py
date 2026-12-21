"""The daily task: when it scores, what it records, and that no failure leaves it.

Run with pytest from the project root:

    python -m pytest validation_tests/test_cosmos_skill_task.py

The database is replaced by an in-memory store with the two functions the task calls, so the
task's own logic runs offline. `test_cosmos_skill_db.py` runs the real SQL against Postgres.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cosmos_skill_support import (
    GAUGES,
    HIS_FIXTURES,
    ROOT,
    FakeNoaa,
    FolderFiles,
    make_client,
    utc,
)
from typing_extensions import override

import backend.checks  # noqa: F401  # registers the checks first, avoiding a circular import
from backend import config
from backend.cosmos_skill import task as task_module
from backend.cosmos_skill.his import CycleFile
from backend.cosmos_skill.job import (
    ArchiveUnavailableError,
    DayResult,
    DayState,
    Schedule,
    StationFiles,
)
from backend.cosmos_skill.task import CosmosSkillTask, Ports, TaskSettings

SCHEDULE = Schedule(hour_utc=22, lookback_days=2, max_attempts=3, retry_gap_s=3600.0)


class MemoryStore:
    """What `day_states` and `record_day` do, held in a dict."""

    def __init__(self) -> None:
        self.rows: dict[date, DayResult] = {}
        self.states: dict[date, DayState] = {}
        self.fail_record = False

    async def day_states(self, _pool: object, days: list[date]) -> dict[date, DayState]:
        return {d: self.states[d] for d in days if d in self.states}

    async def record_day(
        self, _pool: object, result: DayResult, now: datetime, attempt: int
    ) -> None:
        if self.fail_record:
            raise ConnectionError("the database is down")
        known = self.states.get(result.utc_day)
        attempts = max(attempt, known.attempts + 1 if known else 1)
        self.rows[result.utc_day] = result
        self.states[result.utc_day] = DayState(result.status, attempts, now)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> MemoryStore:
    memory = MemoryStore()
    monkeypatch.setattr(task_module, "day_states", memory.day_states)
    monkeypatch.setattr(task_module, "record_day", memory.record_day)
    return memory


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def make_task(
    tmp_path: Path,
    clock: Clock,
    noaa: FakeNoaa | None = None,
    files: StationFiles | None = None,
    day_timeout_s: float = 60.0,
    tick_s: float = 900.0,
    http: httpx.AsyncClient | None = None,
) -> CosmosSkillTask:
    ports = Ports(files or FolderFiles(HIS_FIXTURES), make_client(noaa or FakeNoaa(), tmp_path))
    settings = TaskSettings(GAUGES, SCHEDULE, tick_s, day_timeout_s)
    return CosmosSkillTask(object(), ports, settings, clock, http)


def test_it_scores_yesterday_after_the_hour_and_not_again_once_it_is_ok(
    tmp_path: Path, store: MemoryStore
) -> None:
    clock = Clock(utc(2026, 11, 29, 22, 5))
    task = make_task(tmp_path, clock)
    assert asyncio.run(task.run_due()) == [date(2026, 11, 28), date(2026, 11, 27)]
    assert store.rows[date(2026, 11, 28)].status == "ok"
    assert store.rows[date(2026, 11, 27)].status == "missing"  # no files for it in the fixtures
    clock.now = utc(2026, 11, 29, 22, 20)
    assert asyncio.run(task.run_due()) == []  # the missing day waits out its retry gap
    clock.now = utc(2026, 11, 29, 23, 6)
    assert asyncio.run(task.run_due()) == [date(2026, 11, 27)]
    assert store.states[date(2026, 11, 27)].attempts == 2


def test_yesterday_is_left_alone_before_the_hour(tmp_path: Path, store: MemoryStore) -> None:
    task = make_task(tmp_path, Clock(utc(2026, 11, 29, 21, 59)))
    assert asyncio.run(task.run_due()) == [date(2026, 11, 27)]  # open since 22:00 on the 28th
    assert date(2026, 11, 28) not in store.rows


def test_a_day_stops_being_retried_at_the_attempt_limit(tmp_path: Path, store: MemoryStore) -> None:
    clock = Clock(utc(2026, 11, 29, 22, 5))
    ports = Ports(FolderFiles(HIS_FIXTURES), make_client(FakeNoaa(), tmp_path))
    wide = Schedule(hour_utc=22, lookback_days=4, max_attempts=3, retry_gap_s=3600.0)
    task = CosmosSkillTask(
        object(),
        ports,
        TaskSettings(GAUGES, wide, 900.0, 60.0),
        clock,
    )
    for when in (
        utc(2026, 11, 29, 22, 5),
        utc(2026, 11, 29, 23, 6),
        utc(2026, 11, 30, 22, 5),
        utc(2026, 11, 30, 23, 6),
        utc(2026, 12, 1, 22, 5),
        utc(2026, 12, 1, 23, 6),
    ):
        clock.now = when
        _ = asyncio.run(task.run_due())
    assert store.states[date(2026, 11, 27)].attempts == 3


def test_an_exception_inside_scoring_is_recorded_as_a_failed_day_not_raised(
    tmp_path: Path, store: MemoryStore, caplog: pytest.LogCaptureFixture
) -> None:
    class Broken:
        async def list_cycles(self, _day: date) -> list[str]:
            raise RuntimeError("netcdf exploded")

        async def read(self, _cycle: str) -> Any:
            raise AssertionError("not reached")

    task = make_task(tmp_path, Clock(utc(2026, 11, 29, 22, 5)), files=Broken())
    with caplog.at_level(logging.ERROR):
        due = asyncio.run(task.run_due())
    assert due
    failed = store.rows[date(2026, 11, 28)]
    assert failed.status == "failed"
    assert failed.reason is not None
    assert "RuntimeError: netcdf exploded" in failed.reason
    assert failed.overall is None
    assert "scoring 2026-11-28 raised" in caplog.text


def test_a_day_that_runs_past_its_time_limit_is_recorded_as_failed(
    tmp_path: Path, store: MemoryStore
) -> None:
    class Slow:
        async def fetch(self, *_a: object) -> Any:
            await asyncio.sleep(30)
            raise AssertionError("the day timeout cancels this first")

        async def forget(self, *_a: object) -> None:
            raise AssertionError("not reached")

    ports = Ports(FolderFiles(HIS_FIXTURES), Slow())
    settings = TaskSettings(GAUGES, SCHEDULE, 900.0, 0.2)
    task = CosmosSkillTask(object(), ports, settings, Clock(utc(2026, 11, 29, 22, 5)))
    _ = asyncio.run(task.run_due())
    row = store.rows[date(2026, 11, 28)]
    assert row.status == "failed"
    assert row.reason is not None
    assert "longer than 0.2 s" in row.reason


def test_a_database_fault_when_recording_is_logged_and_does_not_escape(
    tmp_path: Path, store: MemoryStore, caplog: pytest.LogCaptureFixture
) -> None:
    store.fail_record = True
    task = make_task(tmp_path, Clock(utc(2026, 11, 29, 22, 5)))
    with caplog.at_level(logging.ERROR):
        _ = asyncio.run(task.run_due())
    assert "could not record 2026-11-28" in caplog.text
    assert store.rows == {}


class Outage:
    """An archive that is down until `up_at`, counting the days it was asked for."""

    def __init__(self, clock: Clock, up_at: datetime) -> None:
        self.clock = clock
        self.up_at = up_at
        self.asked: list[date] = []
        self.files = FolderFiles(HIS_FIXTURES)

    async def list_cycles(self, day: date) -> list[str]:
        self.asked.append(day)
        if self.clock.now < self.up_at:
            raise ArchiveUnavailableError("K2 did not answer in 60 s")
        return await self.files.list_cycles(day)

    async def read(self, cycle: str) -> CycleFile:
        return await self.files.read(cycle)


def configured_task(tmp_path: Path, clock: Clock, files: StationFiles) -> CosmosSkillTask:
    """A task on the schedule Sentinel ships with."""
    schedule = Schedule(
        config.COSMOS_SKILL_HOUR_UTC,
        config.COSMOS_SKILL_LOOKBACK_DAYS,
        config.COSMOS_SKILL_MAX_ATTEMPTS,
        config.COSMOS_SKILL_RETRY_GAP_S,
    )
    ports = Ports(files, make_client(FakeNoaa(), tmp_path))
    return CosmosSkillTask(object(), ports, TaskSettings(GAUGES, schedule, 900.0, 60.0), clock)


async def run_ticks(task: CosmosSkillTask, clock: Clock, hours: float) -> None:
    """Look for due days at each 15-minute tick for a while."""
    for _ in range(int(hours * 4)):
        _ = await task.run_due()
        clock.now += timedelta(minutes=15)


def test_a_two_day_outage_of_the_archive_costs_no_day_its_score(
    tmp_path: Path, store: MemoryStore
) -> None:
    clock = Clock(utc(2026, 11, 29, 22))
    files = Outage(clock, up_at=clock.now + timedelta(hours=48))
    asyncio.run(run_ticks(configured_task(tmp_path, clock, files), clock, 72))
    day = date(2026, 11, 28)
    assert (store.states[day].status, store.states[day].attempts) == ("ok", 6)
    assert max(state.attempts for state in store.states.values()) <= 6


def test_a_day_that_cannot_be_recorded_waits_out_its_gap_and_keeps_its_attempts(
    tmp_path: Path, store: MemoryStore
) -> None:
    clock = Clock(utc(2026, 11, 29, 22))
    files = Outage(clock, up_at=clock.now)
    task = configured_task(tmp_path, clock, files)
    day = date(2026, 11, 28)
    store.fail_record = True
    asyncio.run(run_ticks(task, clock, 1.9))
    assert files.asked.count(day) == 1  # not once per tick
    asyncio.run(run_ticks(task, clock, 80))
    assert files.asked.count(day) == config.COSMOS_SKILL_MAX_ATTEMPTS


def test_a_day_is_scored_and_recorded_once_the_database_is_back(
    tmp_path: Path, store: MemoryStore
) -> None:
    clock = Clock(utc(2026, 11, 29, 22))
    task = configured_task(tmp_path, clock, Outage(clock, up_at=clock.now))
    store.fail_record = True
    _ = asyncio.run(task.run_due())
    store.fail_record = False
    clock.now += timedelta(hours=2)
    _ = asyncio.run(task.run_due())
    assert store.rows[date(2026, 11, 28)].status == "ok"
    assert store.states[date(2026, 11, 28)].attempts == 2  # the lost one counts
    clock.now += timedelta(hours=100)
    assert date(2026, 11, 28) not in asyncio.run(task.run_due())  # the lost attempt is forgotten


def test_a_database_that_hangs_costs_a_tick_its_time_limit_and_no_more(
    tmp_path: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    ports = Ports(FolderFiles(tmp_path), make_client(FakeNoaa(), tmp_path))
    settings = TaskSettings(GAUGES, SCHEDULE, 900.0, 60.0, db_timeout_s=0.1)
    task = CosmosSkillTask(object(), ports, settings, Clock(utc(2026, 11, 29, 22, 5)))

    async def hang(*_a: object) -> None:
        await asyncio.sleep(30)

    monkeypatch.setattr(task_module, "record_day", hang)
    began = time.monotonic()
    assert len(asyncio.run(task.run_due())) == 2
    monkeypatch.setattr(task_module, "day_states", hang)
    with pytest.raises(TimeoutError):
        _ = asyncio.run(task.run_due())
    assert time.monotonic() - began < 10
    assert store.rows == {}


def test_the_timer_survives_a_failing_tick_and_stop_can_be_called_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[int] = []

    async def broken_states(_pool: object, _days: list[date]) -> dict[date, DayState]:
        calls.append(1)
        raise ConnectionError("no database")

    monkeypatch.setattr(task_module, "day_states", broken_states)
    task = make_task(tmp_path, Clock(utc(2026, 11, 29, 22, 5)), tick_s=0.01)

    async def scenario() -> None:
        await task.start()
        await task.start()  # a second start does nothing
        for _ in range(200):
            if len(calls) >= 3:
                break
            await asyncio.sleep(0.01)
        await task.stop()
        await task.stop()

    with caplog.at_level(logging.ERROR):
        asyncio.run(scenario())
    assert len(calls) >= 3
    assert "tick failed" in caplog.text


def test_the_timer_waits_a_tick_between_looks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks: list[int] = []

    async def count(_pool: object, _days: list[date]) -> dict[date, DayState]:
        looks.append(1)
        await asyncio.sleep(0)
        raise ConnectionError("no database")

    monkeypatch.setattr(task_module, "day_states", count)
    task = make_task(tmp_path, Clock(utc(2026, 11, 29, 22, 5)), tick_s=60.0)

    async def scenario() -> None:
        await task.start()
        await asyncio.sleep(0.3)
        await task.stop()

    asyncio.run(scenario())
    assert len(looks) == 1


def test_stop_in_the_middle_of_a_day_ends_the_timer_before_it_returns(
    tmp_path: Path, store: MemoryStore
) -> None:
    class Slow(FolderFiles):
        @override
        async def list_cycles(self, day: date) -> list[str]:
            reached.set()
            await asyncio.sleep(3600)
            return []

    async def scenario() -> None:
        task = make_task(tmp_path, Clock(utc(2026, 11, 29, 22, 5)), files=Slow(tmp_path))
        await task.start()
        await asyncio.wait_for(reached.wait(), 10)
        timer = task._task  # noqa: SLF001  # the timer that must be over
        assert timer is not None
        await asyncio.wait_for(task.stop(), 10)
        assert timer.cancelled()

    reached = asyncio.Event()
    asyncio.run(scenario())
    assert store.rows == {}


def test_stop_closes_the_http_client_it_owns(tmp_path: Path, store: MemoryStore) -> None:
    http = httpx.AsyncClient()
    task = make_task(tmp_path, Clock(utc(2026, 11, 29, 22, 5)), http=http)

    async def scenario() -> None:
        await task.start()
        await task.stop()

    asyncio.run(scenario())
    assert http.is_closed


@pytest.mark.parametrize(
    ("tick", "timeout", "gauges"), [(0, 1, GAUGES), (1, 0, GAUGES), (1, 1, ())]
)
def test_the_task_refuses_nonsense_settings(
    tick: float, timeout: float, gauges: tuple[str, ...]
) -> None:
    ports = Ports(FolderFiles(HIS_FIXTURES), make_client(FakeNoaa(), Path("/unused")))
    with pytest.raises(ValueError, match="must be above 0"):
        _ = CosmosSkillTask(
            object(),
            ports,
            TaskSettings(gauges, SCHEDULE, tick, timeout),
        )


def test_build_task_reads_the_settings_from_config(tmp_path: Path) -> None:
    from backend import config  # noqa: PLC0415  # read after the environment is set

    built = task_module.build_task(object(), tmp_path / "data", tmp_path / "web-files")
    assert built._settings.gauges == tuple(config.COSMOS_SKILL_GAUGES)  # noqa: SLF001  # what was built
    assert built._http is not None  # noqa: SLF001  # the client the task owns
    asyncio.run(built.stop())


@pytest.mark.parametrize(
    ("env", "enabled"),
    [
        ({"SENTINEL_PROFILE": "aqpi", "SENTINEL_BACKEND_ROOT": "/mnt/k2"}, True),
        ({"SENTINEL_PROFILE": "aqpi"}, False),
        ({"SENTINEL_PROFILE": "xqpi", "SENTINEL_BACKEND_ROOT": "/mnt/k2"}, False),
        (
            {
                "SENTINEL_PROFILE": "aqpi",
                "SENTINEL_BACKEND_ROOT": "/mnt/k2",
                "SENTINEL_COSMOS_SKILL_ENABLED": "0",
            },
            False,
        ),
    ],
)
def test_the_feature_follows_the_profile_the_mount_and_the_switch(
    env: dict[str, str], enabled: bool
) -> None:
    code = "import backend.config as c; print(c.COSMOS_SKILL_ENABLED)"
    clean = {k: v for k, v in os.environ.items() if not k.startswith("SENTINEL_")}
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env={**clean, "SENTINEL_DB_URL": "postgresql://unused/unused", **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str(enabled)


def test_a_missing_netcdf_library_fails_the_day_with_its_name_and_nothing_else(
    tmp_path: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "netCDF4", None)  # an import of it now raises ImportError
    task = make_task(tmp_path, Clock(utc(2026, 11, 29, 22, 5)))
    _ = asyncio.run(task.run_due())
    failed = store.rows[date(2026, 11, 28)]
    assert failed.status == "failed"
    assert failed.reason is not None
    assert "netCDF4" in failed.reason


async def _start(app_module: Any) -> Any:
    return await app_module._start_cosmos_skill(object())  # noqa: SLF001  # the wiring under test


def test_the_app_starts_no_task_when_the_feature_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    import backend.api.app as app_module  # noqa: PLC0415  # after the checks are registered

    monkeypatch.setattr(app_module, "COSMOS_SKILL_ENABLED", False)
    assert asyncio.run(_start(app_module)) is None


def test_the_app_starts_no_task_when_there_is_no_archive_mount(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.api.app as app_module  # noqa: PLC0415  # after the checks are registered

    monkeypatch.setattr(app_module, "COSMOS_SKILL_ENABLED", True)
    monkeypatch.setattr(
        app_module, "SETTINGS", SimpleNamespace(backend_root=None, data_dir=Path("/unused"))
    )
    assert asyncio.run(_start(app_module)) is None


def test_the_app_starts_and_returns_the_built_task(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import backend.api.app as app_module  # noqa: PLC0415  # after the checks are registered

    class Armed:
        started = False

        async def start(self) -> None:
            self.started = True

    built = Armed()
    monkeypatch.setattr(app_module, "COSMOS_SKILL_ENABLED", True)
    monkeypatch.setattr(
        app_module, "SETTINGS", SimpleNamespace(backend_root=tmp_path, data_dir=tmp_path)
    )
    monkeypatch.setattr(task_module, "build_task", lambda *_a: built)
    assert asyncio.run(_start(app_module)) is built
    assert built.started


def test_a_failure_to_arm_the_task_is_logged_and_the_app_goes_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import backend.api.app as app_module  # noqa: PLC0415  # after the checks are registered

    def explode(*_a: object) -> None:
        raise RuntimeError("cannot build")

    monkeypatch.setattr(app_module, "COSMOS_SKILL_ENABLED", True)
    monkeypatch.setattr(
        app_module, "SETTINGS", SimpleNamespace(backend_root=tmp_path, data_dir=tmp_path)
    )
    monkeypatch.setattr(task_module, "build_task", explode)
    with caplog.at_level(logging.ERROR):
        assert asyncio.run(_start(app_module)) is None
    assert "not started" in caplog.text

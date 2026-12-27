"""The daily composite file count: counting, scheduling, failures, and the report's section.

Run with pytest from the project root. The tests marked `needs_db` also need a Postgres that
Sentinel may create its tables in, named by SENTINEL_TEST_DB_URL. They use days in 2001 and
delete them afterward.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import threading
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import pytest

os.environ.setdefault("SENTINEL_DB_URL", "postgresql://unused/unused")

import backend.checks  # noqa: F401  # registers the checks first, avoiding a circular import
from backend import config, digest
from backend.api import app as app_module
from backend.composite_files import task as task_module
from backend.composite_files.count import (
    DayCount,
    FileSet,
    NameRule,
    UnrecognizedNamesError,
    count_names,
    day_folder,
    describe,
    list_names,
    longest_gap,
)
from backend.composite_files.store import StoredCount, load_counts, save_count
from backend.composite_files.task import CompositeCountTask, CountSettings, report_counts
from backend.db.store import _init_codecs

DSN = os.environ.get("SENTINEL_TEST_DB_URL", "")
needs_db = pytest.mark.skipif(not DSN, reason="SENTINEL_TEST_DB_URL is not set")
SCHEMA = Path(__file__).resolve().parent.parent / "backend" / "db" / "schema.sql"

RULE = NameRule(re.compile(config.COMPOSITE_FILE_TS_RE), config.COMPOSITE_FILE_CADENCE_S)
DAY = date(2026, 12, 26)
# The times with no file on 2026-12-26, listed from the archive on 2026-12-27.
RAIN = [
    "07:18",
    "07:20",
    "07:22",
    "08:16",
    "08:26",
    "08:48",
    "09:36",
    "09:46",
    "09:52",
    "10:02",
    "10:08",
    "10:18",
    "10:30",
    "10:36",
    "10:40",
    "10:46",
    "10:50",
    "10:54",
    "11:02",
]
REFLECTIVITY = ["07:18", "07:20", "07:22", "07:24"]


def at(day: date, hhmm: str) -> datetime:
    return datetime.combine(day, time.fromisoformat(hhmm), UTC)


def names(day: date, missing: list[str]) -> list[str]:
    start = datetime.combine(day, time(), UTC)
    times = [start + timedelta(minutes=2 * i) for i in range(720)]
    return [f"COMP_{t:%Y%m%d_%H%M%S}.nc" for t in times if f"{t:%H:%M}" not in missing]


def make_folder(root: Path, day: date, missing: list[str]) -> None:
    folder = day_folder(root, day)
    folder.mkdir(parents=True)
    for name in names(day, missing):
        (folder / name).touch()


# --- counting and wording -------------------------------------------------


@pytest.mark.parametrize(
    ("missing", "text"),
    [
        (RAIN, "701 of 720, 19 missing, longest gap 07:18 to 07:22"),
        (REFLECTIVITY, "716 of 720, 4 missing, longest gap 07:18 to 07:24"),
        ([], "720 of 720, none missing"),
        (["00:00"], "719 of 720, 1 missing at 00:00"),
        (["00:00", "23:58"], "718 of 720, 2 missing, no two in a row"),
        (["03:00", "03:02", "09:00", "09:02"], "716 of 720, 4 missing, longest gap 03:00 to 03:02"),
    ],
)
def test_a_day_is_counted_and_worded(missing: list[str], text: str) -> None:
    count = count_names(names(DAY, missing), DAY, RULE)
    assert [f"{t:%H:%M}" for t in count.missing] == missing
    assert describe(count, RULE.cadence_s) == text


def test_other_names_do_not_count_as_files() -> None:
    others = [
        "COMP_20261225_071800.nc",  # another day
        "COMP_20261226_071900.nc",  # between two times
        "COMP_20261226_071800.nc.tmp",
        "COMP_20261226_071800_rainfall.nc",
        "COMP_20269926_071800.nc",  # no such date
        ".nfs0001",
    ]
    count = count_names(names(DAY, ["07:18"]) + others, DAY, RULE)
    assert count.missing == (at(DAY, "07:18"),)


def test_an_empty_folder_is_a_day_with_no_files() -> None:
    assert count_names([], DAY, RULE).present == 0


def test_a_folder_with_only_strange_names_is_not_counted() -> None:
    with pytest.raises(UnrecognizedNamesError):
        _ = count_names(["composite_1.nc"], DAY, RULE)


def test_an_unknown_count_gives_no_number() -> None:
    count = DayCount(720, (), "the storage did not answer in time")
    assert count.present is None
    assert describe(count, 120) == "count unknown, the storage did not answer in time"


def test_no_gap_when_nothing_is_missing() -> None:
    assert longest_gap([], 120) is None


@pytest.mark.parametrize("cadence", [0, -120, 7])
def test_a_cadence_must_divide_the_day(cadence: int) -> None:
    with pytest.raises(ValueError, match="cadence_s"):
        _ = NameRule(re.compile("x"), cadence)


def test_a_folder_past_the_limit_is_refused(tmp_path: Path) -> None:
    for i in range(3):
        (tmp_path / str(i)).touch()
    assert len(list_names(tmp_path, 3)) == 3
    with pytest.raises(OSError, match="more than 2"):
        _ = list_names(tmp_path, 2)


# --- the task -------------------------------------------------------------


class MemoryStore:
    """What `load_counts` and `save_count` do, held in a dict."""

    def __init__(self) -> None:
        self.rows: dict[tuple[date, str], StoredCount] = {}
        self.fail_save = False
        self.both_saved = asyncio.Event()

    async def load(self, _pool: object, day: date) -> dict[str, StoredCount]:
        return {key: v for (d, key), v in self.rows.items() if d == day}

    async def save(self, _pool: object, day: date, key: str, stored: StoredCount) -> None:
        if self.fail_save:
            raise ConnectionError("the database is down")
        self.rows[day, key] = stored
        if len(self.rows) == 2:
            self.both_saved.set()


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> MemoryStore:
    memory = MemoryStore()
    monkeypatch.setattr(task_module, "load_counts", memory.load)
    monkeypatch.setattr(task_module, "save_count", memory.save)
    return memory


class Rig:
    """A task over two folders in `root`, with a clock the test sets."""

    def __init__(self, root: Path, settings: CountSettings | None = None) -> None:
        self.now = at(DAY + timedelta(days=1), "02:00")
        self.sets = (
            FileSet("rain_rate", "Rain rate", root / "rain"),
            FileSet("reflectivity", "Reflectivity", root / "refl"),
        )
        pool: Any = object()
        self.task = CompositeCountTask(pool, self.sets, RULE, settings, lambda: self.now)

    async def after(self, **delta: float) -> list[str]:
        self.now += timedelta(**delta)
        return await self.task.run_due()


def test_yesterday_is_counted_once_after_the_hour(tmp_path: Path, store: MemoryStore) -> None:
    make_folder(tmp_path / "rain", DAY, RAIN)
    make_folder(tmp_path / "refl", DAY, REFLECTIVITY)
    rig = Rig(tmp_path)

    async def scenario() -> None:
        assert await rig.after(seconds=-1) == []
        assert await rig.after(seconds=1) == ["rain_rate", "reflectivity"]
        assert await rig.after(hours=1) == []
        # A restarted task finds the saved counts.
        again = Rig(tmp_path)
        assert await again.after(hours=5) == []

    asyncio.run(scenario())
    assert store.rows[DAY, "rain_rate"].count.present == 701
    assert store.rows[DAY, "reflectivity"].count.present == 716


def test_a_failed_listing_is_unknown_and_tried_three_times(
    tmp_path: Path, store: MemoryStore
) -> None:
    make_folder(tmp_path / "refl", DAY, [])
    rig = Rig(tmp_path)

    async def scenario() -> None:
        assert await rig.after() == ["rain_rate", "reflectivity"]
        assert store.rows[DAY, "rain_rate"].count.reason == "the day's folder was not found"
        assert await rig.after(minutes=59) == []
        assert await rig.after(minutes=1) == ["rain_rate"]
        assert await rig.after(hours=1) == ["rain_rate"]
        assert await rig.after(hours=1) == []

    asyncio.run(scenario())
    assert store.rows[DAY, "rain_rate"].attempts == 3


def test_a_retry_that_works_replaces_the_unknown(tmp_path: Path, store: MemoryStore) -> None:
    rig = Rig(tmp_path)

    async def scenario() -> None:
        _ = await rig.after()
        make_folder(tmp_path / "rain", DAY, RAIN)
        _ = await rig.after(hours=1)

    asyncio.run(scenario())
    assert store.rows[DAY, "rain_rate"].count.present == 701


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (PermissionError("no"), "the day's folder could not be read"),
        (OSError(5, "I/O error"), "the day's folder could not be read"),
        (TimeoutError("no answer"), "the storage did not answer in time"),
    ],
)
def test_a_read_error_is_an_unknown_count(
    tmp_path: Path,
    store: MemoryStore,
    monkeypatch: pytest.MonkeyPatch,
    error: OSError,
    reason: str,
) -> None:
    def refuse(_folder: Path, _limit: int) -> list[str]:
        raise error

    monkeypatch.setattr(task_module, "list_names", refuse)
    _ = asyncio.run(Rig(tmp_path).after())
    assert {v.count.reason for v in store.rows.values()} == {reason}
    assert {v.count.present for v in store.rows.values()} == {None}


def test_a_stuck_mount_holds_one_thread_and_leaves_the_loop_free(
    tmp_path: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    calls: list[Path] = []

    def hang(folder: Path, _limit: int) -> list[str]:
        calls.append(folder)
        _ = release.wait(30)
        return []

    monkeypatch.setattr(task_module, "list_names", hang)
    rig = Rig(tmp_path, CountSettings(list_timeout_s=0.05))

    async def scenario() -> None:
        try:
            async with asyncio.timeout(5):
                _ = await rig.after()
                _ = await rig.after(hours=1)
        finally:
            release.set()

    asyncio.run(scenario())
    assert len(calls) == 1
    # The second folder was never tried, so no attempt of its own is used up.
    assert {key: v.attempts for (_, key), v in store.rows.items()} == {"rain_rate": 1}
    assert store.rows[DAY, "rain_rate"].count.reason == "the storage did not answer in time"


def test_a_slow_first_folder_leaves_the_second_to_the_next_tick(
    tmp_path: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_folder(tmp_path / "refl", DAY, REFLECTIVITY)
    release, returned = threading.Event(), threading.Event()

    def slow_rain(folder: Path, limit: int) -> list[str]:
        if "rain" in folder.parts:
            _ = release.wait(30)
            returned.set()
            return []
        return list_names(folder, limit)

    monkeypatch.setattr(task_module, "list_names", slow_rain)
    rig = Rig(tmp_path, CountSettings(list_timeout_s=0.2))

    async def scenario() -> None:
        try:
            assert await rig.after() == ["rain_rate"]
        finally:
            release.set()
        assert await asyncio.to_thread(returned.wait, 10)
        async with asyncio.timeout(10):
            while rig.task._io.in_flight:  # noqa: ASYNC110  # the pool has no event to await
                await asyncio.sleep(0.001)
        assert await rig.after(minutes=5) == ["reflectivity"]

    asyncio.run(scenario())
    assert store.rows[DAY, "reflectivity"].count.present == 716


def test_a_count_that_could_not_be_saved_is_saved_later_without_listing(
    tmp_path: Path, store: MemoryStore
) -> None:
    make_folder(tmp_path / "rain", DAY, [])
    make_folder(tmp_path / "refl", DAY, [])
    store.fail_save = True
    rig = Rig(tmp_path)

    async def scenario() -> None:
        assert len(await rig.after()) == 2
        assert await rig.after(minutes=5) == []
        assert store.rows == {}
        store.fail_save = False
        assert await rig.after(minutes=5) == []

    asyncio.run(scenario())
    assert [(v.count.present, v.attempts) for v in store.rows.values()] == [(720, 1)] * 2


def test_the_timer_survives_a_failed_tick_and_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loads: list[date] = []
    third = asyncio.Event()

    async def broken(_pool: object, day: date) -> dict[str, StoredCount]:
        loads.append(day)
        if len(loads) == 3:
            third.set()
        raise ConnectionError("the database is down")

    monkeypatch.setattr(task_module, "load_counts", broken)
    rig = Rig(tmp_path, CountSettings(tick_s=0.001))

    async def scenario() -> None:
        await rig.task.start()
        async with asyncio.timeout(5):
            _ = await third.wait()
        await rig.task.stop()
        await rig.task.stop()
        seen = len(loads)
        await asyncio.sleep(0.02)
        assert len(loads) == seen

    asyncio.run(scenario())


def test_the_app_starts_the_count_from_the_configuration(
    tmp_path: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    yesterday = datetime.now(UTC).date() - timedelta(days=1)
    make_folder(tmp_path / "PRODUCTS/Composite_QPE/composite_SRI", yesterday, RAIN)
    make_folder(tmp_path / "PRODUCTS/Composite_QPE/composite_MAX", yesterday, REFLECTIVITY)
    monkeypatch.setattr(app_module, "COMPOSITE_COUNT_ENABLED", True)
    monkeypatch.setattr(app_module, "SETTINGS", replace(config.SETTINGS, backend_root=tmp_path))
    monkeypatch.setattr(task_module, "CountSettings", lambda: CountSettings(hour_utc=0))
    pool: Any = object()

    async def scenario() -> None:
        task = await app_module._start_composite_count(pool)
        assert task is not None
        async with asyncio.timeout(10):
            _ = await store.both_saved.wait()
        await task.stop()

    asyncio.run(scenario())
    assert {key: v.count.present for (_, key), v in store.rows.items()} == {
        "rain_rate": 701,
        "reflectivity": 716,
    }


@pytest.mark.parametrize(("enabled", "has_root"), [(False, True), (True, False)])
def test_the_app_leaves_the_count_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool, has_root: bool
) -> None:
    settings = replace(config.SETTINGS, backend_root=tmp_path if has_root else None)
    monkeypatch.setattr(app_module, "COMPOSITE_COUNT_ENABLED", enabled)
    monkeypatch.setattr(app_module, "SETTINGS", settings)
    pool: Any = object()
    assert asyncio.run(app_module._start_composite_count(pool)) is None


# --- the report -----------------------------------------------------------


def section(store_rows: dict[str, DayCount], until: datetime, root: Path) -> dict[str, Any]:
    async def load(_pool: object, day: date) -> dict[str, StoredCount]:
        assert day == DAY
        return {k: StoredCount(v, 1, until) for k, v in store_rows.items()}

    pool: Any = object()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(task_module, "load_counts", load)
        return asyncio.run(report_counts(pool, until, Rig(root).sets, RULE))


@pytest.mark.parametrize(
    "until",
    ["2026-12-27T03:00:00+00:00", "2026-12-27T07:00:00-07:00", "2026-12-28T02:59:59+00:00"],
)
def test_the_report_covers_the_last_day_sure_to_be_counted(tmp_path: Path, until: str) -> None:
    rain = count_names(names(DAY, RAIN), DAY, RULE)
    got = section({"rain_rate": rain}, datetime.fromisoformat(until), tmp_path)
    assert got["day"] == "2026-12-26"
    first, second = got["rows"]
    assert (first["present"], first["expected"], len(first["missing"])) == (701, 720, 19)
    assert first["missing"][0] == "2026-12-26T07:18:00+00:00"
    assert second["present"] is None
    assert second["description"] == "count unknown, not counted yet"


@pytest.mark.parametrize(
    "error", [asyncpg.UndefinedTableError("no table"), asyncpg.InternalClientError("lost"), None]
)
def test_an_unreadable_table_leaves_the_rest_of_the_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception | None
) -> None:
    async def broken(_pool: object, _day: date) -> dict[str, StoredCount]:
        if error is None:
            await asyncio.sleep(30)  # a locked table: no answer in time
            return {}
        raise error

    monkeypatch.setattr(task_module, "REPORT_TIMEOUT_S", 0.05)
    monkeypatch.setattr(task_module, "load_counts", broken)
    pool: Any = object()
    got = asyncio.run(
        report_counts(pool, at(DAY + timedelta(days=1), "14:00"), Rig(tmp_path).sets, RULE)
    )
    assert {r["description"] for r in got["rows"]} == {
        "count unknown, the saved count could not be read"
    }


def report(composites: dict[str, Any] | None) -> dict[str, Any]:
    product = {
        "key": "comp_ref",
        "kind": "product",
        "name": "Composite",
        "availability": 100.0,
        "buckets": [],
        "description": "nominal",
    }
    return {
        "since": "2026-12-26T14:00:00+00:00",
        "until": "2026-12-27T14:00:00+00:00",
        "window_label": "Sun 27 Dec 07:00 MST",
        "radars": [],
        "products": [product],
        "composites": composites,
        "runs": 720,
        "excluded": 0,
        "conclusive_pct": 100.0,
    }


def test_both_forms_of_the_email_show_the_counts_and_the_note(tmp_path: Path) -> None:
    rain = count_names(names(DAY, RAIN), DAY, RULE)
    data = report(section({"rain_rate": rain}, at(DAY + timedelta(days=1), "14:00"), tmp_path))
    text, html = digest.render_text(data), digest.render_html(data)
    for body in (text, html):
        assert "2026-12-26 UTC" in body
        assert "701 of 720, 19 missing, longest gap 07:18 to 07:22" in body
        assert "count unknown, not counted yet" in body
    assert "100.0%" in text
    assert digest.AVAILABILITY_NOTE in text
    assert "a count of files" in html


def test_a_deployment_that_does_not_count_has_no_section(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(digest, "COMPOSITE_COUNT_ENABLED", False)
    pool: Any = object()
    assert asyncio.run(digest._composites(pool, at(DAY, "14:00"))) is None
    data = report(None)
    assert "COMPOSITE FILES" not in digest.render_text(data)
    assert "Composite files" not in digest.render_html(data)


def test_a_fault_in_the_feature_costs_only_its_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> NameRule:
        raise RuntimeError("a bug")

    monkeypatch.setattr(task_module, "configured_rule", broken)
    monkeypatch.setattr(digest, "COMPOSITE_COUNT_ENABLED", True)
    monkeypatch.setattr(digest, "SETTINGS", replace(config.SETTINGS, backend_root=tmp_path))
    pool: Any = object()
    assert asyncio.run(digest._composites(pool, at(DAY, "14:00"))) is None


@pytest.mark.parametrize(
    ("profile", "root", "enabled"),
    [("aqpi", "/archive", "True"), ("aqpi", "", "False"), ("xqpi", "/archive", "False")],
)
def test_the_count_is_on_only_with_an_archive_on_aqpi(
    profile: str, root: str, enabled: str
) -> None:
    env = {**os.environ, "SENTINEL_PROFILE": profile, "SENTINEL_BACKEND_ROOT": root}
    code = "from backend import config; print(config.COMPOSITE_COUNT_ENABLED)"
    done = subprocess.run(  # noqa: S603  # this interpreter, fixed code
        [sys.executable, "-c", code],
        env=env,
        cwd=SCHEMA.parents[2],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert done.stdout.strip() == enabled


# --- Postgres -------------------------------------------------------------


def with_pool(scenario: Callable[[asyncpg.Pool], Awaitable[None]], day: date) -> None:
    async def main() -> None:
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2, init=_init_codecs)
        try:
            async with pool.acquire() as conn, conn.transaction():
                _ = await conn.execute("SELECT pg_advisory_xact_lock(26122101)")
                _ = await conn.execute(SCHEMA.read_text())
            await scenario(pool)
        finally:
            _ = await pool.execute("DELETE FROM composite_file_counts WHERE utc_day = $1", day)
            await pool.close()

    asyncio.run(main())


@needs_db
def test_an_unknown_is_replaced_in_postgres_and_a_count_is_kept() -> None:
    day = date(2001, 2, 1)
    now = at(day, "02:00")
    unknown = StoredCount(DayCount(720, (), "no answer"), 1, now)
    counted = StoredCount(count_names(names(day, REFLECTIVITY), day, RULE), 2, now)

    async def scenario(pool: asyncpg.Pool) -> None:
        for stored in (unknown, counted, replace(unknown, attempts=3)):
            await save_count(pool, day, "rain_rate", stored)
            if stored is unknown:
                assert await load_counts(pool, day) == {"rain_rate": unknown}
        assert await load_counts(pool, day) == {"rain_rate": counted}

    with_pool(scenario, day)


class Idle:
    """Stands in for the parts of the app that reach the network."""

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        self.on_result: object = None

    async def start(self) -> None:
        """Do nothing."""

    async def stop(self) -> None:
        """Do nothing."""

    async def aclose(self) -> None:
        """Do nothing."""


@needs_db
def test_the_running_app_counts_and_its_report_shows_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    day = now.date() - timedelta(days=1)
    make_folder(tmp_path / "PRODUCTS/Composite_QPE/composite_SRI", day, RAIN)
    make_folder(tmp_path / "PRODUCTS/Composite_QPE/composite_MAX", day, REFLECTIVITY)
    settings = replace(config.SETTINGS, backend_root=tmp_path, db_url=DSN, archive_enabled=False)
    for module in (app_module, digest):
        monkeypatch.setattr(module, "COMPOSITE_COUNT_ENABLED", True)
        monkeypatch.setattr(module, "SETTINGS", settings)
    for name in ("AlarmEngine", "NetworkMonitor", "BrowserClient", "Scheduler"):
        monkeypatch.setattr(app_module, name, Idle)
    monkeypatch.setattr(Idle, "add_listener", lambda *_: None, raising=False)
    monkeypatch.setattr(task_module, "CountSettings", lambda: CountSettings(hour_utc=0))
    until = datetime.combine(now.date(), time(14), UTC)

    async def saved(pool: asyncpg.Pool) -> None:
        async with asyncio.timeout(20):
            while len(await load_counts(pool, day)) < 2:  # noqa: ASYNC110  # rows, not an event
                await asyncio.sleep(0.02)

    async def scenario(pool: asyncpg.Pool) -> None:
        _ = await pool.execute("DELETE FROM composite_file_counts WHERE utc_day = $1", day)
        app = app_module.create_app()
        async with app_module.lifespan(app):
            await saved(pool)
            assert "composite-count" in {t.get_name() for t in asyncio.all_tasks()}
            data = await digest.compute(pool, since=until - timedelta(days=1), until=until)
        assert "composite-count" not in {t.get_name() for t in asyncio.all_tasks()}
        assert [r["present"] for r in data["composites"]["rows"]] == [701, 716]
        assert "701 of 720, 19 missing" in digest.render_text(data)
        without = await digest.compute(
            pool, since=until - timedelta(days=1), until=until, products=False
        )
        assert without["composites"] is None

    with_pool(scenario, day)


@needs_db
def test_the_real_task_and_report_agree_through_postgres(tmp_path: Path) -> None:
    day = date(2001, 2, 3)
    make_folder(tmp_path / "rain", day, RAIN)
    rig = Rig(tmp_path)
    rig.now = at(day + timedelta(days=1), "02:00")

    async def scenario(pool: asyncpg.Pool) -> None:
        task = CompositeCountTask(pool, rig.sets, RULE, clock=lambda: rig.now)
        assert await task.run_due() == ["rain_rate", "reflectivity"]
        got = await report_counts(pool, rig.now + timedelta(hours=12), rig.sets, RULE)
        assert [r["description"] for r in got["rows"]] == [
            "701 of 720, 19 missing, longest gap 07:18 to 07:22",
            "count unknown, the day's folder was not found",
        ]

    with_pool(scenario, day)

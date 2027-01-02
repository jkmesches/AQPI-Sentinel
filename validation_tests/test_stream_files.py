"""The stream-flow files: reading them for the gauge charts, and the two checks that watch them.

Run with:

    python -m pytest validation_tests/test_stream_files.py

Files are written to a temporary archive in the producers' layout. Times are fixed, and a file's
age is set through its modification time.
"""

from __future__ import annotations

import asyncio
import errno
import gzip
import os
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SENTINEL_DB_URL", "postgresql://unused/unused")

from backend import flow_percentiles, fs_products, stream_files  # noqa: E402  path set up above
from backend.api.routes import upstream  # noqa: E402  path set up above
from backend.checks import layer1_stream_files as checks  # noqa: E402  path set up above
from backend.checks.base import CheckResult  # noqa: E402  path set up above
from backend.checks.layer0_episode import attach_episode_suppression  # noqa: E402  as above
from backend.checks.layer4_image import Layer4ImageCheck  # noqa: E402  path set up above
from backend.config import STREAM_FAIL_S, STREAM_MIN_GAUGES, STREAM_WARN_S  # noqa: E402  as above
from backend.storage_io import StorageIO  # noqa: E402  path set up above

if TYPE_CHECKING:
    from backend.checks.transports import CheckContext

NOW = datetime(2027, 1, 1, 8, 20, tzinfo=UTC)
HOUR = timedelta(hours=1)
MINUTE = timedelta(minutes=1)


def columns(first: datetime, count: int) -> list[str]:
    """Name hourly columns the way both producers do."""
    return [f"{first + n * HOUR:%Y-%m-%d-%H%M}" for n in range(count)]


def table(hours: Sequence[str], rows: Sequence[tuple[str, Sequence[str]]]) -> str:
    """Write a forecast file's text."""
    lines = [",".join(["COMID", *hours]), *(",".join([comid, *cells]) for comid, cells in rows)]
    return "\n".join(lines) + "\n"


def station_table(hours: Sequence[str], rows: Sequence[tuple[str, Sequence[str]]]) -> str:
    """Write an observations file's text, with all the stations on one reach."""
    lines = [",".join(["SiteNo", "COMID", *hours])]
    lines += [",".join([site, "7", *cells]) for site, cells in rows]
    return "\n".join(lines) + "\n"


class Archive:
    """A temporary archive holding stream files."""

    def __init__(self, root: Path) -> None:
        """Use a folder as the archive's root."""
        self.root = root

    def put(self, path: str, text: str | bytes, written: datetime) -> Path:
        """Write one file with a modification time."""
        file = Path(path)
        file.parent.mkdir(parents=True, exist_ok=True)
        _ = file.write_bytes(text if isinstance(text, bytes) else text.encode())
        os.utime(file, (written.timestamp(), written.timestamp()))
        return file

    def forecast(
        self, run: datetime, written: datetime | None = None, text: str | bytes | None = None
    ) -> Path:
        """Write a model run whose values are its own hour, for two reaches."""
        if text is None:
            hours = columns(run + HOUR, 18)
            text = table(hours, [(comid, [f"{run.hour}.5"] * 18) for comid in ("11", "22")])
        return self.put(stream_files.forecast_path(run), text, written or run + 166 * MINUTE)

    def observed(
        self, day: datetime, cells: dict[str, list[str]], first: datetime, written: datetime
    ) -> Path:
        """Write a day's observations, with each gauge's cells from a first hour."""
        count = len(next(iter(cells.values())))
        text = station_table(columns(first, count), list(cells.items()))
        return self.put(stream_files.observed_path(day), text, written)


@pytest.fixture
def archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Archive:
    """Point the reader at an empty archive."""
    monkeypatch.setattr(stream_files, "SETTINGS", SimpleNamespace(backend_root=tmp_path))
    monkeypatch.setattr(stream_files, "STREAM_MIN_REACHES", 2)
    # A pool counts its calls on one event loop, and each test runs its own.
    monkeypatch.setattr(stream_files, "CHART_IO", StorageIO(4, 16))
    monkeypatch.setattr(stream_files, "LIST_IO", StorageIO(1, 1))
    monkeypatch.setattr(stream_files, "CHECK_IO", StorageIO(2, 2))
    return Archive(tmp_path)


@pytest.fixture
def client() -> Iterator[TestClient]:
    """Serve the map's routes, with no way to reach radarca."""
    app = FastAPI()
    app.include_router(upstream.router)
    app.state.context = SimpleNamespace(http=None)
    with TestClient(app) as running:
        yield running


def forecast(comid: str = "11", at: datetime = NOW, now: datetime = NOW) -> dict[str, Any]:
    """Ask for a forecast."""
    return asyncio.run(stream_files.forecast_reply(comid, at, now))


def observed(site: str = "11", at: datetime = NOW) -> dict[str, Any]:
    """Ask for observations."""
    return asyncio.run(stream_files.observed_reply(site, at))


# ---- the table


def parse(text: str) -> stream_files.FlowTable:
    """Parse a table written now."""
    return stream_files.parse_table(text, NOW, stream_files.FORECAST_KEY)


GOOD = table(["2027-01-01-0600", "2027-01-01-0700"], [("11", ["1", ""]), ("22", ["3", "4"])])


def test_a_whole_file_is_read() -> None:
    found = parse(GOOD)
    assert found.hours == ("2027-01-01-0600", "2027-01-01-0700")
    assert found.rows == {"11": ("1", ""), "22": ("3", "4")}


def test_a_file_cut_anywhere_but_after_a_line_is_refused() -> None:
    line_ends = {at + 1 for at, letter in enumerate(GOOD) if letter == "\n"}
    for length in set(range(len(GOOD))) - line_ends:
        with pytest.raises(stream_files.BadStreamFileError):
            _ = parse(GOOD[:length])


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n",
        "COMID\n11\n",
        "COMID,2027-01-01-0600\n",
        "<html>\n<body>\n",
        "COMID,2027-01-01-0600\n11,1,2\n",
        "COMID,2027-01-01-0600\n\n",
        'COMID,2027-01-01-0600\n"11,1\n',
    ],
)
def test_anything_else_is_refused(text: str) -> None:
    with pytest.raises(stream_files.BadStreamFileError):
        _ = parse(text)


def test_two_gauges_on_one_reach_give_its_first_row() -> None:
    text = table(["2027-01-01-0600"], [("11", ["1"]), ("11", ["2"])])
    assert parse(text).rows == {"11": ("1",)}


# ---- the forecast


def test_the_newest_run_is_used_and_named(archive: Archive) -> None:
    _ = archive.forecast(NOW.replace(hour=4, minute=0))
    _ = archive.forecast(NOW.replace(hour=5, minute=0))
    reply = forecast()
    assert reply["init_hour"] == "20270101_05"
    assert reply["headers"][:2] == ["COMID", "2027-01-01-0600"]
    assert reply["values"][:2] == ["11", "5.5"]
    assert len(reply["headers"]) == len(reply["values"]) == 19


def test_the_run_can_be_from_the_day_before(archive: Archive) -> None:
    midnight = datetime(2027, 1, 1, 0, 30, tzinfo=UTC)
    _ = archive.forecast(datetime(2026, 12, 31, 21, tzinfo=UTC))
    assert forecast(at=midnight, now=midnight)["init_hour"] == "20261231_21"


def test_a_half_written_run_gives_way_to_the_one_before(archive: Archive) -> None:
    _ = archive.forecast(NOW.replace(hour=4, minute=0))
    newest = archive.forecast(NOW.replace(hour=5, minute=0))
    whole = newest.read_bytes()
    _ = archive.forecast(NOW.replace(hour=5, minute=0), text=whole[: len(whole) - 7])
    assert forecast()["init_hour"] == "20270101_04"


@pytest.mark.parametrize(("age_s", "hour"), [(0, "04"), (59, "04"), (60, "05"), (-5, "04")])
def test_a_file_must_have_settled_for_a_minute(archive: Archive, age_s: int, hour: str) -> None:
    """A file cut off after a full line looks whole, so its age has to speak for it."""
    _ = archive.forecast(NOW.replace(hour=4, minute=0))
    _ = archive.forecast(NOW.replace(hour=5, minute=0), NOW - timedelta(seconds=age_s))
    assert forecast()["init_hour"] == f"20270101_{hour}"


@pytest.mark.parametrize(("hours_back", "status"), [(6, None), (7, "unavailable")])
def test_the_search_goes_back_six_hours(
    archive: Archive, hours_back: int, status: str | None
) -> None:
    _ = archive.forecast(NOW.replace(minute=0) - hours_back * HOUR, NOW - HOUR)
    assert forecast().get("status") == status


@pytest.mark.parametrize("rows", [[("11", ["1"])], [("11", ["1"]), ("22", [""])]])
def test_a_run_with_too_few_reaches_gives_way_to_the_one_before(
    archive: Archive, rows: list[tuple[str, list[str]]]
) -> None:
    """A write that stalled at the end of a line leaves a well-formed file."""
    _ = archive.forecast(NOW.replace(hour=4, minute=0))
    _ = archive.forecast(NOW.replace(hour=5, minute=0), text=table(["2027-01-01-0600"], rows))
    assert forecast()["init_hour"] == "20270101_04"


@pytest.mark.parametrize(
    ("missing", "run"),
    [((), "20261231_14"), ((14,), "20261231_13"), (tuple(range(8, 15)), None)],
)
def test_the_run_of_18_hours_ago_covers_the_hours_since(
    archive: Archive, missing: tuple[int, ...], run: str | None
) -> None:
    """The chart draws that run as the previous forecast."""
    newest = NOW.replace(minute=0)
    for back in range(3, 32):
        when = newest - back * HOUR
        if not (when.day == 31 and when.hour in missing):
            _ = archive.forecast(when)
    reply = forecast(at=newest - 18 * HOUR)
    assert reply.get("init_hour") == run
    if run is None:
        assert reply["status"] == "unavailable"
    elif not missing:
        assert reply["headers"][1] == "2026-12-31-1500"
        assert reply["headers"][-1] == "2027-01-01-0800"


def test_an_hour_without_a_value_is_blank(archive: Archive) -> None:
    """On the chart, -999999 would press the other lines flat."""
    run = NOW.replace(hour=5, minute=0)
    cells = ["1.5", "-999999", "", "nan", "2"]
    text = table(columns(run + HOUR, 5), [("11", cells), ("22", ["3"] * 5)])
    _ = archive.forecast(run, text=text)
    assert forecast()["values"] == ["11", "1.5", "", "", "", "2"]


def test_a_reach_outside_the_forecast_is_named_so(archive: Archive) -> None:
    _ = archive.forecast(NOW.replace(hour=5, minute=0))
    assert forecast("33") == {"headers": ["COMID"], "values": ["33"], "status": "no_reach"}


def test_only_damaged_files_are_an_error(archive: Archive) -> None:
    _ = archive.forecast(NOW.replace(hour=5, minute=0), text=b"\xff\xfe\x00\n")
    with pytest.raises(stream_files.BadStreamFileError):
        _ = forecast()


def test_a_huge_file_is_not_read_whole(archive: Archive, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream_files, "MAX_BYTES", 100)
    _ = archive.forecast(NOW.replace(hour=5, minute=0))
    with pytest.raises(stream_files.BadStreamFileError, match="larger"):
        _ = forecast()


# ---- the observations


def two_days(upto: datetime) -> tuple[datetime, int]:
    """Return the first hour and the number of columns of a file written at a time."""
    first = upto.replace(hour=0, minute=0) - timedelta(days=1)
    return first, int((upto - first) / HOUR) + 1


def write_observed(
    archive: Archive, at: datetime, cells: Callable[[int], dict[str, list[str]]]
) -> None:
    """Write the file for a time's day, as it was at that time."""
    first, count = two_days(at)
    _ = archive.observed(at, cells(count), first, at)


def test_the_last_24_hours_are_shown(archive: Archive) -> None:
    write_observed(archive, NOW, lambda n: {"11": [str(i) for i in range(n)]})
    reply = observed()
    assert reply["status"] == "ok"
    assert reply["headers"][1] == "2026-12-31-0900"
    assert reply["headers"][-1] == "2027-01-01-0800"
    assert reply["values"] == ["11", *(str(i) for i in range(9, 33))]


def test_before_the_days_file_exists_the_day_before_is_used(archive: Archive) -> None:
    late = datetime(2026, 12, 31, 23, 15, tzinfo=UTC)
    write_observed(archive, late, lambda n: {"11": ["1"] * n})
    reply = observed(at=datetime(2027, 1, 1, 0, 5, tzinfo=UTC))
    assert reply["status"] == "ok"
    assert reply["headers"][-1] == "2026-12-31-2300"


def test_empty_cells_stay_empty_and_are_not_readings(archive: Archive) -> None:
    write_observed(archive, NOW, lambda n: {"11": [""] * n, "22": ["nan"] * (n - 1) + ["0"]})
    assert observed("11")["status"] == "no_observations"
    assert set(observed("11")["values"][1:]) == {""}
    assert observed("22")["status"] == "ok"


@pytest.mark.parametrize(
    ("comid", "at", "status"),
    [("33", NOW, "no_gauge"), ("11", NOW + timedelta(days=5), "unavailable")],
)
def test_why_there_is_no_series(archive: Archive, comid: str, at: datetime, status: str) -> None:
    write_observed(archive, NOW, lambda n: {"11": ["1"] * n})
    assert observed(comid, at) == {"headers": ["SiteNo"], "values": [comid], "status": status}


def test_a_file_that_ends_before_the_window_has_no_series(archive: Archive) -> None:
    first = NOW.replace(hour=0, minute=0) - timedelta(days=1)
    _ = archive.observed(NOW, {"11": ["1"] * 5}, first, NOW)
    assert observed()["status"] == "unavailable"


# ---- trouble with the archive


def test_a_file_replaced_during_the_read_is_read_again(
    archive: Archive, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_observed(archive, NOW, lambda n: {"11": ["1"] * n})
    real, calls = stream_files._read, []

    def stale_once(path: str, key: tuple[str, ...]) -> stream_files.FlowTable:
        calls.append(path)
        if len(calls) == 1:
            raise OSError(errno.ESTALE, "Stale file handle")
        return real(path, key)

    monkeypatch.setattr(stream_files, "_read", stale_once)
    assert observed()["status"] == "ok"
    assert len(calls) == 2


@pytest.fixture
def hung(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Make each read of the archive wait, as a dead mount does."""
    release = threading.Event()

    def wait(path: str, _key: tuple[str, ...]) -> stream_files.FlowTable:
        _ = release.wait(20)
        raise OSError(errno.EIO, path)

    monkeypatch.setattr(stream_files, "FS_TIMEOUT_S", 0.1)
    monkeypatch.setattr(stream_files, "_read", wait)
    threading.Timer(0.5, release.set).start()
    yield
    release.set()


# ---- the map's route


def ask(client: TestClient, kind: str, ts: str) -> tuple[int, dict[str, Any]]:
    """Ask the route the way the map does, for station 11 on reach 22."""
    params = {"comid": "22", "site": "11", "kind": kind, "ts": ts}
    reply = client.get("/api/upstream/stream_data", params=params)
    return reply.status_code, reply.json()


def test_the_route_answers_from_the_archive(archive: Archive, client: TestClient) -> None:
    now = datetime.now(UTC)
    run = now.replace(minute=0, second=0, microsecond=0) - 3 * HOUR
    _ = archive.forecast(run, now - 10 * MINUTE)
    write_observed(archive, now, lambda n: {"11": ["1"] * n})
    status, reply = ask(client, "forecast", f"{now:%Y%m%d_%H}")
    assert (status, reply["init_hour"]) == (200, f"{run:%Y%m%d_%H}")
    status, reply = ask(client, "observed", f"{now:%Y%m%d_%H}")
    assert (status, reply["status"]) == (200, "ok")


@pytest.mark.parametrize(
    "ts", ["", "20270101_8h", "2027-01-01", "../../etc", "20271301_00", "00010101", "00010101_00"]
)
def test_an_unreadable_time_is_refused(archive: Archive, client: TestClient, ts: str) -> None:
    assert ask(client, "observed", ts)[0] == 400


def test_a_bare_date_means_its_midnight(archive: Archive, client: TestClient) -> None:
    write_observed(archive, NOW, lambda n: {"11": ["1"] * n})
    status, reply = ask(client, "observed", "20270101")
    assert (status, reply["headers"][-1]) == (200, "2027-01-01-0000")


@pytest.mark.usefixtures("hung")
@pytest.mark.parametrize("kind", ["forecast", "observed"])
def test_a_hung_archive_is_a_timeout(archive: Archive, client: TestClient, kind: str) -> None:
    assert ask(client, kind, "20270101_08")[0] == 504


def test_a_dead_mount_leaves_the_rest_of_the_app_its_threads(
    archive: Archive, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hundred clicks may hold only the charts' threads, and the checks keep theirs."""
    release = threading.Event()
    waiting: list[str] = []

    def wait(path: str, _key: tuple[str, ...]) -> stream_files.FlowTable:
        waiting.append(threading.current_thread().name)
        _ = release.wait(20)
        raise OSError(errno.EIO, path)

    monkeypatch.setattr(stream_files, "FS_TIMEOUT_S", 0.3)
    monkeypatch.setattr(stream_files, "_read", wait)

    async def crowd() -> tuple[list[BaseException | object], int]:
        pool = stream_files.CHART_IO
        clicks = [stream_files.newest_observed(NOW, pool) for _ in range(100)]
        answers = await asyncio.gather(*clicks, return_exceptions=True)
        held = len(waiting)
        assert await asyncio.wait_for(asyncio.to_thread(int, "7"), 2) == 7
        with pytest.raises(TimeoutError):
            _ = await stream_files.newest_observed(NOW, stream_files.CHECK_IO)
        assert len(waiting) == held + 1
        release.set()
        return list(answers), held

    try:
        answers, held = asyncio.run(crowd())
    finally:
        release.set()
    assert held == 4
    assert all(isinstance(answer, TimeoutError) for answer in answers)


def test_a_damaged_or_unreadable_file_is_a_bad_gateway(
    archive: Archive, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = archive.put(stream_files.observed_path(NOW), "half a li", NOW)
    assert ask(client, "observed", "20270101_08")[0] == 502

    def denied(path: str, _key: tuple[str, ...]) -> stream_files.FlowTable:
        raise PermissionError(errno.EACCES, path)

    monkeypatch.setattr(stream_files, "_read", denied)
    status, reply = ask(client, "observed", "20270101_08")
    assert status == 502
    assert str(archive.root) not in str(reply)


def test_without_an_archive_radarca_is_asked(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    class Radarca:
        async def get(self, url: str, **_: object) -> SimpleNamespace:
            asked.append(url)
            return SimpleNamespace(status_code=200, json=lambda: {"headers": ["COMID"]})

    monkeypatch.setattr(stream_files, "SETTINGS", SimpleNamespace(backend_root=None))
    client.app.state.context = SimpleNamespace(http=Radarca())
    assert ask(client, "forecast", "20270101_08") == (200, {"headers": ["COMID"]})
    assert asked[0].endswith("/api/get_stream_data/22/20270101_08")


# ---- the checks


def run_check(
    monkeypatch: pytest.MonkeyPatch, check: checks._StreamFileCheck, now: datetime = NOW
) -> CheckResult:
    """Run one check at a time."""
    monkeypatch.setattr(checks, "utcnow", lambda: now)
    return asyncio.run(check.run(cast("CheckContext", None)))


AGES = [
    (timedelta(seconds=STREAM_WARN_S), "pass"),
    (timedelta(seconds=STREAM_WARN_S + 1), "warn"),
    (timedelta(seconds=STREAM_FAIL_S), "warn"),
    (timedelta(seconds=STREAM_FAIL_S + 1), "fail"),
]


@pytest.mark.parametrize(("age", "status"), AGES)
def test_the_forecast_is_judged_by_its_age(
    archive: Archive, monkeypatch: pytest.MonkeyPatch, age: timedelta, status: str
) -> None:
    _ = archive.forecast(NOW.replace(hour=1, minute=0), NOW - age)
    result = run_check(monkeypatch, checks.StreamForecastCheck())
    assert result.status == status
    assert result.payload["reaches"] == 2
    assert result.metrics["age_s"] == age.total_seconds()


@pytest.mark.parametrize(("age", "status"), AGES)
def test_the_observations_are_judged_by_their_age(
    archive: Archive, monkeypatch: pytest.MonkeyPatch, age: timedelta, status: str
) -> None:
    written = NOW - age
    first, count = two_days(written)
    cells = {str(i): ["1"] * count for i in range(STREAM_MIN_GAUGES)}
    _ = archive.observed(NOW, cells, first, written)
    assert run_check(monkeypatch, checks.StreamObservedCheck()).status == status


@pytest.mark.parametrize(
    ("gauges", "status"), [(STREAM_MIN_GAUGES, "pass"), (STREAM_MIN_GAUGES - 1, "warn")]
)
def test_too_few_reporting_gauges_warn(
    archive: Archive, monkeypatch: pytest.MonkeyPatch, gauges: int, status: str
) -> None:
    def cells(count: int) -> dict[str, list[str]]:
        # The newest hour is mostly blank when the file is written, so a reading one hour
        # before it counts. A gauge that stopped four hours ago doesn't.
        fresh = {f"f{i}": [""] * (count - 2) + ["1", ""] for i in range(gauges)}
        silent = {f"s{i}": ["1"] * (count - 3) + [""] * 3 for i in range(214 - gauges)}
        return fresh | silent

    write_observed(archive, NOW.replace(minute=15), cells)
    result = run_check(monkeypatch, checks.StreamObservedCheck())
    assert (result.status, result.payload["reporting"]) == (status, gauges)
    assert ("fewer than" in result.summary) == (status == "warn")


@pytest.mark.parametrize("check", [checks.StreamForecastCheck, checks.StreamObservedCheck])
def test_no_file_in_a_day_fails(
    archive: Archive, monkeypatch: pytest.MonkeyPatch, check: type[checks._StreamFileCheck]
) -> None:
    assert run_check(monkeypatch, check()).status == "fail"


def test_a_damaged_file_fails_and_says_why(
    archive: Archive, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = archive.put(stream_files.observed_path(NOW), "half a li", NOW)
    result = run_check(monkeypatch, checks.StreamObservedCheck())
    assert result.status == "fail"
    assert "cut short" in result.summary


@pytest.mark.usefixtures("hung")
@pytest.mark.parametrize("check", [checks.StreamForecastCheck, checks.StreamObservedCheck])
def test_a_hung_archive_is_an_error_and_not_a_failure(
    archive: Archive, monkeypatch: pytest.MonkeyPatch, check: type[checks._StreamFileCheck]
) -> None:
    result = run_check(monkeypatch, check())
    assert result.status == "error"
    assert "no answer" in result.summary


def test_an_unreadable_archive_is_an_error(
    archive: Archive, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(path: str, _key: tuple[str, ...]) -> stream_files.FlowTable:
        raise PermissionError(errno.EACCES, "Permission denied", path)

    monkeypatch.setattr(stream_files, "_read", denied)
    result = run_check(monkeypatch, checks.StreamObservedCheck())
    assert result.status == "error"
    assert "can't be read" in result.summary


def test_the_dashboard_gets_the_age_and_the_time_left(
    archive: Archive, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = archive.forecast(NOW.replace(hour=5, minute=0), NOW - timedelta(seconds=STREAM_FAIL_S / 4))
    result = run_check(monkeypatch, checks.StreamForecastCheck())
    assert result.metrics == {"age_s": STREAM_FAIL_S / 4, "headroom": 0.75, "reaches": 2.0}
    assert result.payload["run"] == "2027-01-01T05:00:00+00:00"


def test_a_long_stall_keeps_its_true_age(archive: Archive, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = archive.forecast(NOW.replace(minute=0) - 23 * HOUR)
    result = run_check(monkeypatch, checks.StreamForecastCheck())
    assert result.status == "fail"
    assert result.metrics["age_s"] > 20 * 3600


# ---- the list of gauges


def test_the_list_names_its_gauges_and_marks_one_fetched_station_a_reach(
    client: TestClient,
) -> None:
    sites = client.get("/api/upstream/stream_gauges").json()["sites"]
    assert len(sites) == 468
    assert all(site["name"] and site["site_no"].isdigit() for site in sites)
    assert {site["kind"] for site in sites} == {"river", "canal", "reservoir", "release"}
    fetched = [site["comid"] for site in sites if site["status"] == "R"]
    assert len(fetched) == len(set(fetched)) == 47
    farad = next(site for site in sites if site["name"] == "Truckee River at Farad")
    assert (farad["comid"], farad["site_no"], farad["status"]) == ("8933532", "10346000", "B")


FARAD = "10346000"


def live(client: TestClient) -> set[str]:
    """Return the station numbers the map draws as live."""
    reply = client.get("/api/upstream/stream_gauges").json()
    assert reply["count"] == 468
    return {site["site_no"] for site in reply["sites"] if site["status"] == "R"}


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    """Give the gauge list a clock the test can move, and empty its memory."""
    now = [NOW.timestamp()]
    monkeypatch.setattr(upstream, "_time", SimpleNamespace(time=lambda: now[0]))
    upstream._LIVE_SITES_CACHE.clear()
    upstream._NORMALS.clear()
    # A lock belongs to one event loop, and each test runs its own.
    monkeypatch.setattr(upstream, "_LIVE_SITES_LOCK", asyncio.Lock())
    yield now
    upstream._LIVE_SITES_CACHE.clear()


def test_with_an_archive_a_live_gauge_is_one_that_reported_in_a_day(
    archive: Archive, client: TestClient, clock: list[float]
) -> None:
    def cells(count: int) -> dict[str, list[str]]:
        stopped = ["3"] + [""] * (count - 1)
        return {FARAD: [""] * (count - 2) + ["0", ""], "10310400": stopped, "99": ["1"] * count}

    write_observed(archive, NOW, cells)
    assert live(client) == {FARAD}


def test_the_live_gauges_outlast_a_failed_read_and_then_recover(
    archive: Archive, client: TestClient, clock: list[float]
) -> None:
    write_observed(archive, NOW, lambda n: {FARAD: ["1"] * n})
    assert live(client) == {FARAD}
    _ = archive.put(stream_files.observed_path(NOW), "half a li", NOW)
    clock[0] += 301
    assert live(client) == {FARAD}, "a damaged file keeps the last list"
    write_observed(archive, NOW, lambda n: {"10310400": ["1"] * n})
    clock[0] += 59
    assert live(client) == {FARAD}, "a failed read is tried again after a minute"
    clock[0] += 2
    assert live(client) == {"10310400"}
    write_observed(archive, NOW, lambda n: {FARAD: ["1"] * n})
    clock[0] += 299
    assert live(client) == {"10310400"}, "a good read lasts five minutes"
    clock[0] += 2
    assert live(client) == {FARAD}


@pytest.mark.usefixtures("hung")
def test_a_hung_archive_still_gives_a_gauge_list(
    archive: Archive, client: TestClient, clock: list[float]
) -> None:
    assert len(live(client)) == 47


@pytest.mark.usefixtures("clock")
def test_busy_charts_do_not_change_which_gauges_are_live(
    archive: Archive, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full chart pool refused the list's read, and the list shipped in the image took over."""
    write_observed(archive, NOW, lambda n: {FARAD: ["1"] * n})
    release = threading.Event()
    full = StorageIO(1, 1)
    monkeypatch.setattr(stream_files, "CHART_IO", full)
    sites: list[dict[str, object]] = [{"site_no": FARAD, "status": "B"}]

    async def crowd() -> list[list[dict[str, object]]]:
        held = asyncio.create_task(full.run(release.wait, 5, timeout_s=5))
        await asyncio.sleep(0)
        with pytest.raises(TimeoutError):
            _ = await stream_files.observed_reply(FARAD, NOW)
        reads = (upstream._with_live_status(sites, NOW.timestamp()) for _ in range(20))
        replies = await asyncio.gather(*reads)
        release.set()
        _ = await held
        return replies

    replies = asyncio.run(crowd())
    assert [reply[0]["status"] for reply in replies] == ["R"] * 20


# ---- the flow on the list

NAPA = "11458000"
CANAL = "10351300"
# In cubic meters per second. USGS's 75th and 90th percentile for the Napa River near Napa are
# 475.5 and 1550 cubic feet per second on January 1, and 516.5 and 1818 on December 31.
NAPA_ABOVE = f"{1000 * 0.028316846592:.6f}"


def napa(client: TestClient) -> dict[str, Any]:
    """Return what the list says of the Napa River near Napa."""
    sites = client.get("/api/upstream/stream_gauges").json()["sites"]
    return next(site for site in sites if site["site_no"] == NAPA)


def test_the_list_ranks_a_river_and_not_a_canal(
    archive: Archive, client: TestClient, clock: list[float]
) -> None:
    def cells(count: int) -> dict[str, list[str]]:
        return {NAPA: ["9"] * (count - 2) + [NAPA_ABOVE, ""], CANAL: ["9"] * count}

    write_observed(archive, NOW, cells)
    found = napa(client)
    assert (found["flow_m3s"], found["flow_at"]) == (float(NAPA_ABOVE), "2027-01-01T07:00Z")
    assert (found["flow_class"], found["flow_day"]) == ("above", "12-31"), "still December there"
    assert 75 < found["percentile"] <= 90
    sites = client.get("/api/upstream/stream_gauges").json()["sites"]
    canal = next(site for site in sites if site["site_no"] == CANAL)
    assert canal["status"] == "R"
    assert canal["flow_m3s"] == 9
    assert "flow_class" not in canal
    assert sum("flow_class" in site for site in sites) == 1


@pytest.mark.parametrize(
    ("silent", "mean"), [((), 12.5), ((3, 9), (300 - 4 - 10) / 22), ((3, 9, 15), None)]
)
def test_a_mean_takes_the_24_hours_to_the_reading_and_needs_22(
    archive: Archive, silent: tuple[int, ...], mean: float | None
) -> None:
    """The newest two hours are empty, and the 24 before them count up from 1."""

    def cells(count: int) -> dict[str, list[str]]:
        day = ["" if n in silent else str(n + 1) for n in range(24)]
        return {"11": ["999"] * (count - 26) + day + ["", ""]}

    write_observed(archive, NOW, cells)
    reading = asyncio.run(stream_files.latest_readings(NOW))["11"]
    assert reading.flow_m3s == 24
    assert reading.mean_m3s == (None if mean is None else pytest.approx(mean))


FREEPORT = "11447650"


def test_freeport_keeps_its_class_while_the_tide_turns_its_flow(
    archive: Archive, client: TestClient, clock: list[float]
) -> None:
    """The mean stays at 1000 cubic meters per second, which is above normal there."""

    def cells(count: int) -> dict[str, list[str]]:
        return {FREEPORT: [("2100", "-100")[n % 2] for n in range(count)]}

    found = []
    for hour in range(2):
        at = NOW + hour * HOUR
        clock[0] = at.timestamp()
        write_observed(archive, at, cells)
        sites = client.get("/api/upstream/stream_gauges").json()["sites"]
        found.append(next(site for site in sites if site["site_no"] == FREEPORT))
    assert {one["flow_m3s"] for one in found} == {2100, -100}
    assert [one["flow_mean_m3s"] for one in found] == [1000, 1000]
    assert found[0]["flow_class"] == found[1]["flow_class"]


def test_a_rank_is_dropped_when_no_newer_reading_can_be_read(
    archive: Archive, client: TestClient, clock: list[float]
) -> None:
    write_observed(archive, NOW, lambda n: {NAPA: [NAPA_ABOVE] * n})
    assert napa(client)["flow_class"] == "above"
    _ = archive.put(stream_files.observed_path(NOW), "half a li", NOW)
    clock[0] += 3 * 3600
    assert napa(client)["flow_class"] == "above", "the 08Z reading is 3 hours and 20 minutes old"
    clock[0] += 3600
    found = napa(client)
    assert found["status"] == "R"
    assert "flow_class" not in found


@pytest.mark.parametrize("damage", ["missing", "empty", "cut short", "another table"])
def test_without_the_percentiles_the_list_is_plain(
    archive: Archive,
    client: TestClient,
    clock: list[float],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    damage: str,
) -> None:
    path = tmp_path / "flow_percentiles.csv.gz"
    whole = flow_percentiles.FILE.read_bytes()
    if damage != "missing":
        content = {"empty": b"", "cut short": whole[:5000], "another table": gzip.compress(b"a,b")}
        _ = path.write_bytes(content[damage])
    real = flow_percentiles.read_normals
    monkeypatch.setattr(flow_percentiles, "read_normals", lambda days: real(days, path))
    write_observed(archive, NOW, lambda n: {NAPA: [NAPA_ABOVE] * n})
    found = napa(client)
    assert (found["status"], "flow_m3s" in found, "flow_class" in found) == ("R", True, False)
    _ = path.write_bytes(whole)
    clock[0] += 301
    assert napa(client)["flow_class"] == "above", "a file that can be read again is used"


def test_any_other_trouble_with_the_percentiles_is_neutral_too(
    archive: Archive, client: TestClient, clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_days: frozenset[str]) -> flow_percentiles.Normals:
        raise RuntimeError("something new")

    monkeypatch.setattr(flow_percentiles, "read_normals", broken)
    write_observed(archive, NOW, lambda n: {NAPA: [NAPA_ABOVE] * n})
    found = napa(client)
    assert (found["status"], "flow_class" in found) == ("R", False)


def test_a_clock_that_is_set_back_gives_a_new_list(
    archive: Archive, client: TestClient, clock: list[float]
) -> None:
    write_observed(archive, NOW, lambda n: {NAPA: [NAPA_ABOVE] * n})
    assert napa(client)["flow_at"] == "2027-01-01T08:00Z"
    clock[0] -= 3 * 3600
    assert napa(client)["flow_at"] == "2027-01-01T05:00Z"
    _ = archive.put(stream_files.observed_path(NOW), "half a li", NOW)
    clock[0] -= 3600
    found = napa(client)
    assert found["status"] == "R"
    assert "flow_class" not in found, "the last reading is from an hour that hasn't come"


@pytest.mark.usefixtures("clock")
def test_the_rest_of_the_app_runs_while_the_percentiles_are_read(
    archive: Archive, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read on the event loop would hold up each request and each check."""
    write_observed(archive, NOW, lambda n: {NAPA: [NAPA_ABOVE] * n})
    reading, release = threading.Event(), threading.Event()

    def slow(_days: frozenset[str]) -> flow_percentiles.Normals:
        reading.set()
        _ = release.wait(5)
        return {}

    monkeypatch.setattr(flow_percentiles, "read_normals", slow)

    async def both() -> bool:
        sites: list[dict[str, object]] = [{"site_no": NAPA, "kind": "river", "tidal": False}]
        listed = asyncio.create_task(upstream._with_live_status(sites, NOW.timestamp()))
        # A blocked loop comes back here only once the read has given up.
        free = await asyncio.to_thread(reading.wait, 5) and not listed.done()
        release.set()
        _ = await listed
        return free

    assert asyncio.run(both())


def test_the_percentiles_are_read_once_a_day(
    archive: Archive, client: TestClient, clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[set[str]] = []
    real = flow_percentiles.read_normals

    def counted(days: frozenset[str]) -> flow_percentiles.Normals:
        asked.append(set(days))
        return real(days)

    monkeypatch.setattr(flow_percentiles, "read_normals", counted)
    for hour in range(-2, 4):
        at = NOW + hour * HOUR
        clock[0] = at.timestamp()
        write_observed(archive, at, lambda n: {NAPA: [NAPA_ABOVE] * n})
        assert "flow_class" in napa(client)
    assert asked == [{"12-31"}, {"01-01"}], "08Z is midnight at the gauges"
    assert set(upstream._NORMALS) == {"01-01"}, "the day before isn't kept"


@pytest.mark.parametrize(
    "cell",
    ["", " ", "nan", "NaN", "inf", "-inf", "Ice", "Eqp", "-999999", "1e300", "-1e6", "1_000", "٣"],
)
def test_a_cell_without_a_number_is_no_reading(archive: Archive, cell: str) -> None:
    assert not stream_files.has_reading(cell)
    write_observed(archive, NOW, lambda n: {"11": ["1"] * (n - 1) + [cell]})
    reply = observed()
    assert reply["status"] == "ok"
    assert reply["values"][-1] == ""
    assert reply["values"][-2] == "1"


@pytest.mark.parametrize("cell", ["0", "-634.297364", "1e-3", " 5 "])
def test_zero_and_reversed_flow_are_readings(cell: str) -> None:
    assert stream_files.has_reading(cell)


def test_two_stations_on_one_reach_have_their_own_readings(archive: Archive) -> None:
    """The file by reach gave both the same readings."""
    write_observed(archive, NOW, lambda n: {"11": ["1"] * n, "22": ["-634.297364"] * n})
    assert set(observed("11")["values"][1:]) == {"1"}
    assert set(observed("22")["values"][1:]) == {"-634.297364"}


def test_the_file_by_reach_is_not_taken_for_one_by_station(archive: Archive) -> None:
    _ = archive.put(stream_files.observed_path(NOW), GOOD, NOW)
    with pytest.raises(stream_files.BadStreamFileError, match="SiteNo"):
        _ = observed()


# ---- the image checks' parents


@pytest.mark.parametrize(
    ("root", "kind", "name", "parents"),
    [
        ("/archive", "xband", "XSCV", ["layer2.backend.XSCV"]),
        ("/archive", "mosaic", "comp_ref", ["layer1.backend.comp_ref"]),
        (None, "xband", "XSCV", ["layer2.radar.XSCV", "layer0.origin.alive"]),
        (None, "mosaic", "comp_ref", ["layer1.product.comp_ref", "layer0.origin.alive"]),
    ],
)
def test_an_image_check_depends_on_the_source_it_reads(
    monkeypatch: pytest.MonkeyPatch, root: str | None, kind: str, name: str, parents: list[str]
) -> None:
    monkeypatch.setattr(fs_products, "SETTINGS", SimpleNamespace(backend_root=root))
    check = Layer4ImageCheck(kind=kind, identifier=name)
    assert check.depends_on == parents
    wired = attach_episode_suppression([check])
    assert wired == (0 if root else 1), "only an image from radarca is excused by its slow spells"

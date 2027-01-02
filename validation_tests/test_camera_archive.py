"""Saving the camera pictures: which are saved, which days are kept, and failures. No network."""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from own_schema import dsn_of, own_schema
from PIL import Image, ImageDraw

os.environ.setdefault("SENTINEL_DB_URL", "postgresql://unused/unused")

import backend.api.app as app_module
from backend import config
from backend.camera_archive.days import ALL_HOURS, DayRecord, flood_alerts, read_record
from backend.camera_archive.files import RECORD, Outcome, PictureFiles, is_unavailable_card
from backend.camera_archive.task import (
    ALERTS_URL,
    CAMERA_LIST,
    ArchiveSettings,
    CameraArchiveTask,
    NotReadyError,
    build_task,
)
from backend.storage_io import StorageNotMountedError

ROOT = Path(__file__).resolve().parent.parent
DSN = os.environ.get("SENTINEL_TEST_DB_URL", "")
# Real answers of 2027-01-02. The list of alerts has the San Francisco office's and four others.
REAL = ROOT / "validation_tests" / "fixtures" / "cameras"
NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
TODAY = NOW.date()
OFFICE = "NWS San Francisco CA"
URL = "https://cameras.test/a.jpg"
ALL = DayRecord(hours=ALL_HOURS)


def encoded(size: tuple[int, int], kind: str) -> bytes:
    """Make a plain image file."""
    out = io.BytesIO()
    Image.new("RGB", size, (90, 100, 110)).save(out, kind)
    return out.getvalue()


def jpeg(
    color: tuple[int, int, int] = (90, 100, 110), ink: tuple[int, int, int] = (0, 0, 0)
) -> bytes:
    """Draw a picture the size of Caltrans's, with two lines of large letters on it."""
    image = Image.new("RGB", (320, 260), color)
    pen = ImageDraw.Draw(image)
    for top in (80, 125):
        for left in range(60, 260, 24):
            pen.rectangle((left, top, left + 7, top + 28), fill=ink)
    pen.rectangle((0, 240, 320, 260), fill=(80, 80, 80))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=90)
    return out.getvalue()


PICTURE = jpeg()
CARD = jpeg((255, 255, 255), (0, 0, 102))


# --- The card -------------------------------------------------------------------------------


def test_the_card_is_told_from_pictures() -> None:
    assert is_unavailable_card(CARD)
    assert not is_unavailable_card(PICTURE)
    assert not is_unavailable_card(jpeg((255, 255, 255), (255, 255, 255)))  # washed out


def test_the_real_card_is_told_from_a_real_picture() -> None:
    assert is_unavailable_card((REAL / "caltrans-card.jpg").read_bytes())
    assert not is_unavailable_card((REAL / "caltrans-picture.jpg").read_bytes())


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"<html>busy</html>",
        PICTURE[: len(PICTURE) // 2],
        encoded((320, 260), "PNG"),
        encoded((2001, 1000), "JPEG"),
    ],
)
def test_a_damaged_or_odd_picture_is_refused(content: bytes) -> None:
    with pytest.raises(OSError, match=r"."):
        is_unavailable_card(content)


def test_the_largest_picture_is_taken() -> None:
    assert not is_unavailable_card(encoded((2000, 1000), "JPEG"))


def test_a_huge_picture_is_refused_before_it_is_unpacked(monkeypatch: pytest.MonkeyPatch) -> None:
    def unpack(*_args: object) -> None:
        pytest.fail("the picture was unpacked")

    content = encoded((3000, 3000), "JPEG")
    monkeypatch.setattr(Image.Image, "convert", unpack)
    with pytest.raises(OSError, match="3000 x 3000"):
        is_unavailable_card(content)


# --- The alerts and a day's record ----------------------------------------------------------


def alert(event: str = "Coastal Flood Advisory", **over: object) -> dict[str, Any]:
    """Build one alert as the weather service sends it, in effect at NOW."""
    times = {
        "onset": "2027-01-01T16:37:00-08:00",
        "effective": "2027-01-01T16:37:00-08:00",
        "ends": "2027-01-05T12:00:00-08:00",
        "expires": "2027-01-02T10:00:00-08:00",
    }
    given = {"event": event, "senderName": OFFICE, "messageType": "Update", **times, **over}
    return {"properties": given}


@pytest.mark.parametrize(
    ("one", "found"),
    [
        (alert(), {"Coastal Flood Advisory"}),
        (alert("Flash Flood Warning"), {"Flash Flood Warning"}),
        (alert("Flood Watch", ends=None), {"Flood Watch"}),
        (alert("Flood Watch", ends=None, expires="2027-01-02T03:00:00-08:00"), set()),
        (alert("Flood Watch", onset=None), {"Flood Watch"}),
        (alert("Wind Advisory"), set()),
        (alert(senderName="NWS San Diego CA"), set()),
        (alert(messageType="Cancel"), set()),
        (alert(onset="2027-01-03T05:00:00-08:00"), set()),
        (alert(ends="2027-01-02T03:59:59-08:00"), set()),
        (alert(ends="2027-01-02T04:00:00-08:00"), {"Coastal Flood Advisory"}),
    ],
)
def test_which_alerts_count(one: dict[str, Any], found: set[str]) -> None:
    assert flood_alerts({"features": [one]}, OFFICE, NOW) == found


def test_no_alerts_is_an_answer() -> None:
    assert flood_alerts({"features": []}, OFFICE, NOW) == frozenset()


def test_a_real_list_of_alerts_has_the_offices_flood_alert() -> None:
    reply = json.loads((REAL / "alerts.json").read_text())
    here = flood_alerts(reply, config.CAMERA_ALERT_OFFICE, NOW)
    assert here == {"Coastal Flood Advisory"}
    later = NOW + timedelta(days=4)
    assert flood_alerts(reply, config.CAMERA_ALERT_OFFICE, later) == frozenset()


@pytest.mark.parametrize(
    "reply",
    [
        None,
        [],
        {},
        {"features": None},
        {"features": [{}]},
        {"features": [alert(onset="soon")]},
        {"features": [], "pagination": {"next": "https://api.weather.gov/alerts?cursor=2"}},
    ],
)
def test_a_reply_without_alerts_is_not_the_same_as_none(reply: object) -> None:
    with pytest.raises(ValueError, match=r"."):
        flood_alerts(reply, OFFICE, NOW)


def test_a_day_is_ordinary_only_when_each_hour_was_checked() -> None:
    record = DayRecord()
    for hour in range(23):
        record = record.checked(hour, frozenset())
    assert not record.ordinary
    assert record.checked(23, frozenset()).ordinary
    assert not record.checked(23, frozenset({"Flood Watch"})).ordinary
    assert read_record(record.to_json()) == record


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{}",
        "[]",
        "null",
        '{"alerts": [], "hours": [24]}',
        '{"alerts": [], "hours": [true]}',
        '{"alerts": [1], "hours": []}',
        '{"alerts": "", "hours": []}',
    ],
)
def test_a_damaged_record_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match=r"."):
        read_record(text)


# --- The files ------------------------------------------------------------------------------


def saved(root: Path) -> list[str]:
    """Name all the files under the camera folder."""
    folder = root / "cameras"
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())


def test_a_picture_goes_under_its_utc_day(tmp_path: Path) -> None:
    files = PictureFiles(tmp_path, None)
    evening = datetime(2027, 1, 1, 18, 5, 9, tzinfo=timezone(timedelta(hours=-8)))
    assert files.save("TV950", evening, PICTURE) is Outcome.SAVED
    assert files.save("TV950", evening, PICTURE) is Outcome.THERE
    assert saved(tmp_path) == ["2027-01-02/TV950/20270102T020509Z.jpg"]
    assert (tmp_path / "cameras" / saved(tmp_path)[0]).read_bytes() == PICTURE


def test_a_card_is_not_saved(tmp_path: Path) -> None:
    assert PictureFiles(tmp_path, None).save("TVE75", NOW, CARD) is Outcome.CARD
    assert not (tmp_path / "cameras").exists()


@pytest.mark.parametrize("camera", ["", "..", "a/b", "../x", "a\n", "a" * 81])
def test_an_id_cannot_name_another_folder(tmp_path: Path, camera: str) -> None:
    with pytest.raises(ValueError, match="not a camera id"):
        PictureFiles(tmp_path, None).save(camera, NOW, PICTURE)


def test_nothing_is_written_to_a_share_that_is_not_there(tmp_path: Path) -> None:
    files = PictureFiles(tmp_path, ".here")
    for act in (
        lambda: files.save("TV950", NOW, PICTURE),
        lambda: files.note(TODAY, 1, frozenset()),
        lambda: files.ordinary_days(TODAY, 90, 10),
        lambda: files.delete_day(date(2026, 1, 1), TODAY, 90),
    ):
        with pytest.raises(StorageNotMountedError):
            act()
    assert list(tmp_path.iterdir()) == []


def test_a_write_that_fails_leaves_no_part(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(OSError, match="No space left"):
        PictureFiles(tmp_path, None).save("TV950", NOW, PICTURE)
    assert saved(tmp_path) == []


def day_of(root: Path, day: date, record: str | None) -> Path:
    """Make a day's folder with one picture."""
    folder = root / "cameras" / day.isoformat()
    (folder / "TV950").mkdir(parents=True)
    (folder / "TV950" / "a.jpg").write_bytes(b"x")
    if record is not None:
        (folder / RECORD).write_text(record)
    return folder


@pytest.mark.parametrize(
    ("age", "record", "deleted"),
    [
        (91, ALL.to_json(), True),
        (90, ALL.to_json(), False),
        (1, ALL.to_json(), False),
        (500, replace(ALL, alerts=frozenset({"Flood Watch"})).to_json(), False),
        (500, replace(ALL, hours=ALL_HOURS - {3}).to_json(), False),
        (500, None, False),
        (500, "{", False),
    ],
)
def test_which_days_are_deleted(
    tmp_path: Path,
    age: int,
    record: str | None,
    deleted: bool,  # noqa: FBT001  a parametrized case
) -> None:
    day = TODAY - timedelta(days=age)
    folder = day_of(tmp_path, day, record)
    files = PictureFiles(tmp_path, None)
    assert files.ordinary_days(TODAY, 90, 10) == ([day] if deleted else [])
    # The delete looks for itself, whoever asks.
    assert files.delete_day(day, TODAY, 90) == deleted
    assert folder.exists() != deleted


def test_a_delete_that_stops_half_way_is_finished_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = date(2026, 1, 1)
    folder = day_of(tmp_path, day, ALL.to_json())
    for name in ("AAA", "zzz"):
        (folder / name).mkdir()
        (folder / name / "b.jpg").write_bytes(b"x")
    files = PictureFiles(tmp_path, None)
    real, calls = shutil.rmtree, []

    def stop_at_the_second(path: Path) -> None:
        calls.append(path.name)
        if len(calls) == 2:  # noqa: PLR2004  the second camera
            raise OSError(5, "Input/output error")
        real(path)

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", stop_at_the_second)
        with pytest.raises(OSError, match="Input/output"):
            files.delete_day(day, TODAY, 90)
    assert saved(tmp_path) == [
        "2026-01-01/TV950/a.jpg",
        "2026-01-01/day.json",
        "2026-01-01/zzz/b.jpg",
    ]
    assert files.ordinary_days(TODAY, 90, 10) == [day]
    assert files.delete_day(day, TODAY, 90)
    assert not folder.exists()


def test_a_record_that_cannot_be_read_keeps_only_its_own_day(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    odd = day_of(tmp_path, date(2026, 1, 1), None)
    (odd / RECORD).mkdir()
    _ = day_of(tmp_path, date(2026, 1, 2), ALL.to_json())
    assert PictureFiles(tmp_path, None).ordinary_days(TODAY, 90, 10) == [date(2026, 1, 2)]
    assert "2026-01-01 is kept" in caplog.text


def test_only_day_folders_are_touched(tmp_path: Path) -> None:
    root = tmp_path / "cameras"
    elsewhere = day_of(tmp_path / "other", date(2020, 1, 1), ALL.to_json())
    root.mkdir()
    (root / "2020-01-01").symlink_to(elsewhere)
    (root / "2020-01-02").write_text("a file")
    for name in ("notes", "20200103", "2020-W01-1"):
        (root / name).mkdir()
        (root / name / RECORD).write_text(ALL.to_json())
    files = PictureFiles(tmp_path, None)
    before = sorted(p.name for p in root.iterdir())
    assert files.ordinary_days(TODAY, 90, 10) == []
    assert not files.delete_day(date(2020, 1, 1), TODAY, 90)  # the link
    assert sorted(p.name for p in root.iterdir()) == before
    assert (elsewhere / "TV950" / "a.jpg").exists()


def test_the_oldest_go_first_and_only_so_many(tmp_path: Path) -> None:
    days = [date(2026, 1, n) for n in (3, 1, 2)]
    for day in days:
        _ = day_of(tmp_path, day, ALL.to_json())
    files = PictureFiles(tmp_path, None)
    assert files.ordinary_days(TODAY, 90, 2) == sorted(days)[:2]
    with pytest.raises(ValueError, match="at least 1"):
        files.ordinary_days(TODAY, 0, 2)
    with pytest.raises(ValueError, match="at least 1"):
        files.delete_day(days[0], TODAY, 0)


def test_a_damaged_record_is_never_replaced(tmp_path: Path) -> None:
    folder = day_of(tmp_path, TODAY, "{")
    with pytest.raises(ValueError, match=r"."):
        PictureFiles(tmp_path, None).note(TODAY, 5, frozenset())
    assert (folder / RECORD).read_text() == "{"


# --- The task -------------------------------------------------------------------------------


class Raw(httpx.AsyncByteStream):
    """An answer's body as it comes over the wire, whatever the headers say of it."""

    def __init__(self, content: bytes) -> None:
        self._content = content

    async def __aiter__(self) -> AsyncIterator[bytes]:
        """Give the body in parts of 64 KB."""
        for start in range(0, len(self._content), 65_536):
            yield self._content[start : start + 65_536]


class Service:
    """The cameras and the weather service, with answers the test sets."""

    def __init__(self) -> None:
        self.now = NOW
        self.ahead = timedelta()
        self.content = PICTURE
        self.taken: datetime | None = NOW - timedelta(minutes=2)
        self.etag = '"1"'
        self.status = 200
        self.over: dict[str, str] = {}
        self.alerts: object = {"features": []}
        self.asked: list[httpx.Request] = []

    def answer(self, request: httpx.Request) -> httpx.Response:
        """Answer one request. The services' clock is `ahead` of the computer's."""
        self.asked.append(request)
        given = {"date": format_datetime(self.now + self.ahead, usegmt=True)}
        content = self.content
        if str(request.url) == ALERTS_URL:
            content = json.dumps(self.alerts).encode()
        elif request.headers.get("if-none-match") == self.etag:
            return httpx.Response(304)
        else:
            given["etag"] = self.etag
            if self.taken:
                given["last-modified"] = format_datetime(self.taken, usegmt=True)
        given.update(self.over)
        sent = [(name.encode(), value.encode("latin-1")) for name, value in given.items()]
        return httpx.Response(self.status, stream=Raw(content), headers=sent)

    def task(
        self, root: Path, marker: str | None = None, **limits: float | timedelta
    ) -> CameraArchiveTask:
        """Build a task with one camera."""
        return CameraArchiveTask(
            {"TV950": URL},
            PictureFiles(root, marker),
            ArchiveSettings(**limits),  # type: ignore[arg-type]  # the tests' own values
            httpx.MockTransport(self.answer),
            lambda: self.now,
        )


def camera(task: CameraArchiveTask) -> dict[str, Any]:
    """Return what the API says of the one camera."""
    [only] = task.status()["cameras"]
    return dict(only)


def test_a_new_picture_is_saved_once(tmp_path: Path) -> None:
    service = Service()
    task = service.task(tmp_path)

    async def rounds() -> None:
        for _ in range(3):
            await task.save_pictures()
        service.etag, service.taken = '"2"', NOW + timedelta(minutes=3)
        await task.save_pictures()

    asyncio.run(rounds())
    assert saved(tmp_path) == [
        "2027-01-02/TV950/20270102T115800Z.jpg",
        "2027-01-02/TV950/20270102T120300Z.jpg",
    ]
    assert camera(task)["saved"] == 2
    assert camera(task)["state"] == "working"
    assert [r.headers.get("if-none-match") for r in service.asked] == [None, '"1"', '"1"', '"1"']
    assert {r.headers["accept-encoding"] for r in service.asked} == {"identity"}


def test_a_picture_saved_before_a_restart_is_not_counted_again(tmp_path: Path) -> None:
    service = Service()
    asyncio.run(service.task(tmp_path).save_pictures())
    task = service.task(tmp_path)
    asyncio.run(task.save_pictures())
    assert camera(task)["saved"] == 0
    assert camera(task)["state"] == "working"
    assert camera(task)["last_picture_at"] == "2027-01-02T11:58:00+00:00"


def test_a_camera_that_stopped_is_not_working(tmp_path: Path) -> None:
    service = Service()
    task = service.task(tmp_path)

    async def rounds() -> None:
        await task.save_pictures()
        service.now = NOW + timedelta(days=2)
        await task.save_pictures()  # nothing new, by a 304

    asyncio.run(rounds())
    assert camera(task)["state"] == "no new pictures"
    asyncio.run(service.task(tmp_path).save_pictures())
    assert [r.headers.get("if-none-match") for r in service.asked] == [None, '"1"', None]


def test_an_old_picture_is_loaded_once(tmp_path: Path) -> None:
    service = Service()
    service.taken = NOW - timedelta(days=3)
    task = service.task(tmp_path)

    async def rounds() -> None:
        await task.note_alerts()
        for _ in range(3):
            await task.save_pictures()

    asyncio.run(rounds())
    assert [r.headers.get("if-none-match") for r in service.asked[1:]] == [None, '"1"', '"1"']
    assert camera(task)["state"] == "no new pictures"


def test_a_picture_refused_by_a_wrong_clock_is_saved_once_the_clock_is_right(
    tmp_path: Path,
) -> None:
    service = Service()
    task = service.task(tmp_path)

    async def rounds() -> None:
        await task.note_alerts()
        service.now = NOW + timedelta(days=3)
        await task.save_pictures()
        assert saved(tmp_path) == ["2027-01-02/day.json"]
        service.now = NOW
        await task.save_pictures()

    asyncio.run(rounds())
    assert camera(task)["saved"] == 1


def test_a_failure_does_not_change_what_a_camera_was(tmp_path: Path) -> None:
    service = Service()
    service.content = CARD
    task = service.task(tmp_path)

    async def rounds() -> list[str]:
        states = []
        for etag in ('"1"', '"2"', '"1"'):
            service.status = 500 if etag == '"2"' else 200
            service.etag = etag
            await task.save_pictures()
            states.append(camera(task)["state"])
        return states

    assert asyncio.run(rounds()) == ["unavailable", "failed", "unavailable"]


def test_a_name_for_the_picture_that_cannot_be_sent_is_left_out(tmp_path: Path) -> None:
    service = Service()
    service.etag = '"é"'
    task = service.task(tmp_path)

    async def rounds() -> None:
        for _ in range(3):
            await task.save_pictures()

    asyncio.run(rounds())
    assert len(service.asked) == 3
    assert camera(task)["state"] == "working"


def test_a_camera_that_is_down_says_so_and_comes_back(tmp_path: Path) -> None:
    service = Service()
    service.content = CARD
    task = service.task(tmp_path)

    async def rounds() -> None:
        await task.save_pictures()
        await task.save_pictures()
        assert camera(task) == {
            "id": "TV950",
            "state": "unavailable",
            "last_picture_at": None,
            "saved": 0,
        }
        service.content, service.etag = PICTURE, '"2"'
        await task.save_pictures()

    asyncio.run(rounds())
    assert camera(task)["state"] == "working"


@pytest.mark.parametrize("hours", [-25, 25])
def test_a_picture_from_another_day_is_left(tmp_path: Path, hours: int) -> None:
    service = Service()
    service.taken = NOW + timedelta(hours=hours)
    task = service.task(tmp_path)
    asyncio.run(task.save_pictures())
    assert saved(tmp_path) == []
    assert camera(task)["state"] == "no new pictures"


@pytest.mark.parametrize(
    ("spoil", "why"),
    [
        # The body is a good picture, so only the named fault can refuse it.
        (lambda s: setattr(s, "status", 500), "500"),
        (lambda s: setattr(s, "status", 302), "302"),
        (lambda s: setattr(s, "taken", None), "no last-modified header"),
        (lambda s: setattr(s, "content", b"<html>"), "cannot identify image"),
        (lambda s: setattr(s, "content", PICTURE + b"x" * 2_000_000), "over 2000000 bytes"),
        (lambda s: setattr(s, "over", {"content-encoding": "gzip, gzip"}), "compressed"),
    ],
)
def test_a_failed_camera_is_logged_once_and_asked_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, spoil: Callable[[Service], None], why: str
) -> None:
    service = Service()
    spoil(service)
    task = service.task(tmp_path)

    async def rounds() -> None:
        for _ in range(3):
            await task.save_pictures()
        assert camera(task)["state"] == "failed"
        service.status, service.taken, service.content, service.over = 200, NOW, PICTURE, {}
        await task.save_pictures()

    with caplog.at_level("INFO", logger="backend.camera_archive.task"):
        asyncio.run(rounds())
    told = [r.getMessage() for r in caplog.records]
    assert [why in m for m in told if "failed" in m] == [True]
    assert len([m for m in told if "works again" in m]) == 1
    assert camera(task)["state"] == "working"
    assert len(saved(tmp_path)) == 1


def test_a_picture_the_store_refused_is_asked_for_again(tmp_path: Path) -> None:
    service = Service()
    task = service.task(tmp_path, marker=".here")

    async def rounds() -> None:
        await task.save_pictures()
        assert camera(task)["state"] == "failed"
        (tmp_path / ".here").touch()
        await task.save_pictures()

    asyncio.run(rounds())
    assert camera(task)["saved"] == 1


def test_a_stuck_share_holds_one_thread_and_no_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    calls = []

    def hang(*_args: object) -> Outcome:
        calls.append(threading.current_thread().name)
        assert release.wait(10)
        return Outcome.SAVED

    service = Service()
    task = service.task(tmp_path, file_timeout_s=0.05)
    monkeypatch.setattr(PictureFiles, "save", hang)

    async def rounds() -> None:
        for _ in range(4):
            await task.save_pictures()

    try:
        asyncio.run(asyncio.wait_for(rounds(), 5))
    finally:
        release.set()
    assert len(calls) == 1
    assert camera(task)["state"] == "failed"


def test_a_slow_answer_is_given_up(tmp_path: Path) -> None:
    async def drip(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(10)
        return httpx.Response(200)

    task = CameraArchiveTask(
        {"TV950": URL},
        PictureFiles(tmp_path, None),
        ArchiveSettings(request_timeout_s=0.05),
        httpx.MockTransport(drip),
        lambda: NOW,
    )
    asyncio.run(asyncio.wait_for(task.save_pictures(), 5))
    assert camera(task)["state"] == "failed"


def test_an_alert_marks_the_day(tmp_path: Path) -> None:
    service = Service()
    task = service.task(tmp_path)

    async def rounds() -> None:
        await task.note_alerts()
        service.alerts, service.now = {"features": [alert()]}, NOW + timedelta(hours=1)
        await task.note_alerts()
        service.alerts, service.now = {"features": []}, NOW + timedelta(hours=2)
        await task.note_alerts()

    asyncio.run(rounds())
    record = json.loads((tmp_path / "cameras" / "2027-01-02" / RECORD).read_text())
    assert record == {"alerts": ["Coastal Flood Advisory"], "hours": [12, 13, 14]}
    assert task.status()["flood_alerts"] == []
    assert service.asked[0].headers["user-agent"]


def test_a_failed_look_up_leaves_the_hour_open(tmp_path: Path) -> None:
    service = Service()
    service.alerts = {"title": "busy"}
    with pytest.raises(ValueError, match=r"."):
        asyncio.run(service.task(tmp_path).note_alerts())
    assert not (tmp_path / "cameras").exists()


@pytest.mark.parametrize("minutes", [-400_000, -6, 6, 60])
def test_a_wrong_clock_notes_nothing(tmp_path: Path, minutes: int) -> None:
    service = Service()
    service.ahead = timedelta(minutes=minutes)
    task = service.task(tmp_path)
    with pytest.raises(ValueError, match="by the weather service"):
        asyncio.run(task.note_alerts())
    assert not (tmp_path / "cameras").exists()
    assert task.status()["flood_alerts_checked_at"] is None


def test_a_look_up_is_noted_by_the_services_clock(tmp_path: Path) -> None:
    service = Service()
    service.now = datetime(2027, 1, 2, 23, 58, tzinfo=UTC)
    service.ahead = timedelta(minutes=4)
    asyncio.run(service.task(tmp_path).note_alerts())
    record = json.loads((tmp_path / "cameras" / "2027-01-03" / RECORD).read_text())
    assert record["hours"] == [0]


def test_a_look_up_without_a_time_is_refused(tmp_path: Path) -> None:
    service = Service()
    service.over = {"date": "soon"}
    with pytest.raises(ValueError, match=r"."):
        asyncio.run(service.task(tmp_path).note_alerts())
    assert not (tmp_path / "cameras").exists()


@pytest.mark.parametrize("days", [-400, 400])
def test_a_clock_that_jumps_deletes_nothing_new(tmp_path: Path, days: int) -> None:
    young = day_of(tmp_path, TODAY - timedelta(days=1), ALL.to_json())
    service = Service()
    task = service.task(tmp_path)

    async def jump() -> date | None:
        await task.save_pictures()
        await task.note_alerts()
        service.now = NOW + timedelta(days=days)
        return await task.clean_up()

    assert asyncio.run(jump()) is None
    assert young.exists()


def test_old_ordinary_days_go_by_the_set_limit(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    ages = (29, 30, 31, 32)
    folders = [day_of(tmp_path, TODAY - timedelta(days=n), ALL.to_json()) for n in ages]
    task = Service().task(tmp_path, keep_days=30)

    async def rounds() -> list[date | None]:
        await task.save_pictures()
        await task.note_alerts()
        return [await task.clean_up() for _ in range(3)]

    with caplog.at_level("INFO", logger="backend.camera_archive.files"):
        *gone, last = asyncio.run(rounds())
    assert gone == [TODAY - timedelta(days=n) for n in (32, 31)]
    assert last is None
    assert [f.exists() for f in folders] == [True, True, False, False]
    assert [f"deleted the ordinary day {day}" in caplog.text for day in gone] == [True, True]


@pytest.mark.parametrize("missing", ["pictures", "recent pictures", "alerts", "recent alerts"])
def test_nothing_goes_before_both_services_answered(tmp_path: Path, missing: str) -> None:
    folder = day_of(tmp_path, TODAY - timedelta(days=100), ALL.to_json())
    service = Service()
    task = service.task(tmp_path, trust_s=-1.0 if missing == "recent alerts" else 3600.0)

    async def rounds() -> None:
        if missing != "pictures":
            await task.save_pictures()
        if missing == "recent pictures":
            service.now = NOW + timedelta(days=1, minutes=1)
        if missing != "alerts":
            await task.note_alerts()
        _ = await task.clean_up()

    with pytest.raises(NotReadyError):
        asyncio.run(rounds())
    assert folder.exists()


def test_a_day_that_cannot_go_does_not_hold_up_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = TODAY - timedelta(days=101), TODAY - timedelta(days=100)
    for day in (first, second):
        _ = day_of(tmp_path, day, ALL.to_json())
    real = PictureFiles.delete_day

    def refuse_the_first(files: PictureFiles, day: date, today: date, keep_days: int) -> bool:
        if day == first:
            raise OSError(13, "Permission denied")
        return real(files, day, today, keep_days)

    monkeypatch.setattr(PictureFiles, "delete_day", refuse_the_first)
    task = Service().task(tmp_path)

    async def rounds() -> date | None:
        await task.save_pictures()
        await task.note_alerts()
        return await task.clean_up()

    assert asyncio.run(rounds()) == second


def test_a_backlog_goes_a_day_at_a_time_between_the_rounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    days = [TODAY - timedelta(days=n) for n in (102, 101, 100)]
    for day in days:
        _ = day_of(tmp_path, day, ALL.to_json())
    service = Service()
    real, rounds_at = PictureFiles.delete_day, []

    def count_the_rounds(files: PictureFiles, day: date, today: date, keep_days: int) -> bool:
        rounds_at.append(sum(str(r.url) == URL for r in service.asked))
        return real(files, day, today, keep_days)

    monkeypatch.setattr(PictureFiles, "delete_day", count_the_rounds)
    task = service.task(tmp_path, pictures_every_s=0.03, tick_s=0.01)

    async def run() -> None:
        task.start()
        async with asyncio.timeout(5):
            while len(rounds_at) < len(days):  # noqa: ASYNC110  the count is what is waited for
                await asyncio.sleep(0.01)
        await task.stop()

    asyncio.run(run())
    assert rounds_at == sorted(set(rounds_at))  # a round before each delete


def test_a_clean_up_that_was_not_ready_is_tried_again_soon(tmp_path: Path) -> None:
    folder = day_of(tmp_path, TODAY - timedelta(days=100), ALL.to_json())
    service = Service()
    service.status = 503
    task = service.task(tmp_path, pictures_every_s=0.03, alerts_every_s=0.03, tick_s=0.01)

    async def run() -> None:
        task.start()
        await asyncio.sleep(0.1)
        assert folder.exists()
        service.status = 200
        async with asyncio.timeout(5):
            while folder.exists():  # noqa: ASYNC110  the folder is what is waited for
                await asyncio.sleep(0.01)
        await task.stop()

    asyncio.run(run())


def test_the_rounds_run_on_their_schedule_and_stop(tmp_path: Path) -> None:
    service = Service()
    task = service.task(
        tmp_path, pictures_every_s=0.05, alerts_every_s=60.0, cleanup_every_s=60.0, tick_s=0.01
    )

    async def run() -> None:
        task.start()
        task.start()
        async with asyncio.timeout(5):
            while len(service.asked) < 5:  # noqa: ASYNC110  the count is what is waited for
                await asyncio.sleep(0.01)
        await task.stop()
        await task.stop()
        count = len(service.asked)
        await asyncio.sleep(0.1)
        assert len(service.asked) == count

    asyncio.run(run())
    asked = [str(r.url) for r in service.asked]
    assert asked.count(ALERTS_URL) == 1
    assert asked.count(URL) >= 4


def test_one_failing_job_does_not_stop_the_others(tmp_path: Path) -> None:
    service = Service()
    service.alerts = {}
    task = service.task(tmp_path, pictures_every_s=0.02, alerts_every_s=0.02, tick_s=0.01)

    async def run() -> None:
        task.start()
        async with asyncio.timeout(5):
            while len(service.asked) < 8:  # noqa: ASYNC110  the count is what is waited for
                await asyncio.sleep(0.01)
        await task.stop()

    asyncio.run(run())
    assert camera(task)["saved"] == 1


# --- The settings ---------------------------------------------------------------------------


def test_the_servers_list_is_the_maps_caltrans_cameras(tmp_path: Path) -> None:
    shown = json.loads((ROOT / "frontend/static/data/cameras-aqpi.json").read_text())
    expected = {
        view["id"]: view["url"]
        for feature in shown["features"]
        if feature["properties"]["owner"] == "Caltrans"
        for view in feature["properties"]["views"]
    }
    assert json.loads(CAMERA_LIST.read_text()) == expected
    task = build_task(tmp_path, None, 90, config.CAMERA_ALERT_OFFICE)
    assert [c["id"] for c in task.status()["cameras"]] == list(expected)


def test_it_is_off_unless_asked_for() -> None:
    assert config.CAMERA_ARCHIVE_ENABLED is False
    with pytest.raises(ValueError, match="keep_days"):
        build_task(Path("/nowhere"), None, 0, OFFICE)


@pytest.mark.parametrize(
    ("value", "days"), [("", 90), (" 30 ", 30), ("0", 0), ("ten", 0), ("-5", 0), ("²", 0)]
)
def test_a_wrong_number_of_days_stops_only_the_saving(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, value: str, days: int
) -> None:
    monkeypatch.setenv("SENTINEL_CAMERA_KEEP_DAYS", value)
    assert config._load().camera_keep_days == days
    assert ("SENTINEL_CAMERA_KEEP_DAYS must be" in caplog.text) == (value in {"ten", "-5", "²"})


@pytest.mark.parametrize(
    ("given", "on"),
    [
        ({"SENTINEL_CAMERA_ARCHIVE_ENABLED": "1"}, True),
        ({}, False),
        ({"SENTINEL_CAMERA_ARCHIVE_ENABLED": "1", "SENTINEL_ARCHIVE_ENABLED": "0"}, False),
        ({"SENTINEL_CAMERA_ARCHIVE_ENABLED": "1", "SENTINEL_PROFILE": "xqpi"}, False),
    ],
)
def test_it_needs_the_archive_and_cameras_on_the_map(
    tmp_path: Path,
    given: dict[str, str],
    on: bool,  # noqa: FBT001  a parametrized case
) -> None:
    kept = {k: v for k, v in os.environ.items() if not k.startswith("SENTINEL_")}
    env = {**kept, "SENTINEL_DB_URL": "postgresql://unused/unused", "PYTHONPATH": str(ROOT)}
    done = subprocess.run(
        [sys.executable, "-c", "from backend import config; print(config.CAMERA_ARCHIVE_ENABLED)"],
        env={**env, **given},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert done.stdout.split()[-1] == str(on)


class Idle:
    """Stands in for the parts of the app that reach the network."""

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        self.on_result: object = None
        self.stopped = 0

    async def start(self) -> None:
        """Do nothing."""

    async def stop(self) -> None:
        """Note the stop."""
        self.stopped += 1

    async def aclose(self) -> None:
        """Do nothing."""

    def add_listener(self, _listener: object) -> None:
        """Do nothing."""

    def status(self) -> dict[str, int]:
        """Give a status to recognize."""
        return {"keep_days": 12}


@pytest.mark.skipif(not DSN, reason="SENTINEL_TEST_DB_URL is not set")
def test_the_running_app_shows_the_saving_and_stops_it(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("AlarmEngine", "NetworkMonitor", "BrowserClient", "Scheduler"):
        monkeypatch.setattr(app_module, name, Idle)
    saving = Idle()
    monkeypatch.setattr(app_module, "_start_camera_archive", lambda: saving)

    async def scenario() -> None:
        async with own_schema(DSN) as schema:
            settings = replace(config.SETTINGS, db_url=dsn_of(DSN, schema), archive_enabled=False)
            monkeypatch.setattr(app_module, "SETTINGS", settings)
            app = app_module.create_app()
            async with app_module.lifespan(app):
                transport = httpx.ASGITransport(app)
                async with httpx.AsyncClient(transport=transport, base_url="http://app") as client:
                    reply = await client.get("/api/cameras/saved")
                assert reply.json() == {"enabled": True, "keep_days": 12}
                assert saving.stopped == 0

    asyncio.run(scenario())
    assert saving.stopped == 1


def test_the_app_saves_with_the_settings_it_was_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    started: list[CameraArchiveTask] = []

    def note(task: CameraArchiveTask) -> None:
        started.append(task)

    monkeypatch.setattr(CameraArchiveTask, "start", note)
    settings = replace(config.SETTINGS, archive_root=tmp_path, camera_keep_days=45)
    monkeypatch.setattr(app_module, "SETTINGS", settings)
    assert app_module._start_camera_archive() is None  # it is off
    monkeypatch.setattr(app_module, "CAMERA_ARCHIVE_ENABLED", True)
    task = app_module._start_camera_archive()
    assert task is not None
    assert started == [task]
    assert task.status()["keep_days"] == 45
    assert len(task.status()["cameras"]) == len(json.loads(CAMERA_LIST.read_text()))

    monkeypatch.setattr(app_module, "SETTINGS", replace(settings, camera_keep_days=0))
    assert app_module._start_camera_archive() is None
    assert "the rest of sentinel runs without it" in caplog.text


@pytest.mark.parametrize(
    "name", ["docker-compose.prod.yml", "docker-compose.ghcr.yml", "docker-compose.deploy.yml"]
)
def test_the_settings_reach_the_container(name: str) -> None:
    text = (ROOT / "ops" / name).read_text()
    for setting in ("SENTINEL_CAMERA_ARCHIVE_ENABLED", "SENTINEL_CAMERA_KEEP_DAYS"):
        assert f"{setting}:" in text
        assert f"{setting}=" in (ROOT / "ops" / ".env.prod.example").read_text()

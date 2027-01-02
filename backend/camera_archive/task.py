"""The background task that saves the camera pictures, and its view for the API.

Nothing here opens an alarm. A camera or a service that fails is logged when it starts to fail
and when it works again, and it is asked again at each round.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, TypeVar

import httpx

from ..storage_io import StorageIO
from .days import flood_alerts
from .files import Outcome, PictureFiles

log = logging.getLogger(__name__)
T = TypeVar("T")

CAMERA_LIST = Path(__file__).resolve().parent.parent / "reference" / "saved_cameras.json"
ALERTS_URL = "https://api.weather.gov/alerts/active?area=CA"
# The weather service refuses a request that doesn't name its client. Nothing is asked for in
# compressed form, because a few kilobytes of it can unpack to gigabytes.
HEADERS = {"User-Agent": "camera-archive/1.0", "Accept-Encoding": "identity"}


class NotReadyError(Exception):
    """It isn't certain yet which days are old."""


@dataclass(frozen=True)
class ArchiveSettings:
    """How often things are done, and the limits on them.

    Attributes:
        keep_days: Days that all pictures are kept. Days with a flood alert are kept for good.
        office: The forecast office whose flood alerts count.
        pictures_every_s: Seconds between rounds of the cameras, which change every 5 minutes.
        alerts_every_s: Seconds between look-ups of the alerts.
        cleanup_every_s: Seconds between clean-ups.
        tick_s: Seconds between looks at what is due.
        request_timeout_s: The longest one request may take in all.
        file_timeout_s: The longest one call to the store may take.
        delete_timeout_s: The same for deleting a day, which has about 3,400 files.
        picture_bytes: The largest picture that is read. Caltrans's have 13 to 70 KB.
        alerts_bytes: The largest list of alerts that is read.
        max_age: A picture older than this isn't saved. A camera that stopped sends its last one.
        max_skew: How far the computer's clock may be from the weather service's.
        trust_s: Seconds for which a look-up of the alerts vouches for the time.
        most_tried: The most old days that one clean-up tries. It deletes one of them.
    """

    keep_days: int = 90
    office: str = "NWS San Francisco CA"
    pictures_every_s: float = 120.0
    alerts_every_s: float = 600.0
    cleanup_every_s: float = 86_400.0
    tick_s: float = 10.0
    request_timeout_s: float = 30.0
    file_timeout_s: float = 30.0
    delete_timeout_s: float = 600.0
    picture_bytes: int = 2_000_000
    alerts_bytes: int = 20_000_000
    max_age: timedelta = timedelta(days=1)
    max_skew: timedelta = timedelta(minutes=5)
    trust_s: float = 3600.0
    most_tried: int = 10


@dataclass
class CameraState:
    """What the last rounds found at one camera.

    Attributes:
        url: The picture's address.
        etag: The header that names the newest picture, for asking only for a newer one.
        taken_at: When the newest picture was made.
        card: Whether that one was the card of a camera that is down.
        saved_at: When the last saved picture was made.
        saved: How many were saved since the start.
    """

    url: str
    etag: str | None = None
    taken_at: datetime | None = None
    card: bool = False
    saved_at: datetime | None = None
    saved: int = 0

    def describe(self, now: datetime, max_age: timedelta) -> str:
        """Say how the camera does, in words.

        It is worked out at each call, since a camera that stopped goes on answering that it
        has nothing new.

        Args:
            now: The current time, with a zone.
            max_age: How old the newest picture of a working camera may be.

        Returns:
            The state, as `docs/11-camera-pictures.md` lists them.
        """
        if self.taken_at is None:
            return "not asked yet"
        if self.card:
            return "unavailable"
        return "no new pictures" if abs(now - self.taken_at) > max_age else "working"


@dataclass(frozen=True)
class LookUp:
    """One look-up of the flood alerts.

    Attributes:
        alerts: The kinds of alert that were in effect.
        served: The time by the weather service's clock.
        at: The monotonic clock then, in seconds.
    """

    alerts: list[str]
    served: datetime
    at: float


@dataclass(frozen=True)
class Reply:
    """An answer that was read in full. `content` is None when nothing has changed."""

    headers: httpx.Headers
    content: bytes | None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if when else None


def _header_time(headers: httpx.Headers, name: str) -> datetime:
    """Read a time from an answer's headers.

    Raises:
        ValueError: If it isn't there or isn't a time.
    """
    value = headers.get(name)
    if value is None:
        raise ValueError(f"the answer has no {name} header")
    return parsedate_to_datetime(value).astimezone(UTC)


class CameraArchiveTask:
    """Saves new pictures, notes the flood alerts, and deletes old ordinary days.

    Args:
        cameras: The pictures' addresses by camera id.
        files: Where they are saved.
        settings: The schedule and limits.
        transport: How requests are made, replaceable in tests.
        clock: The current time with a zone, replaceable in tests.

    Raises:
        ValueError: If `keep_days` is under 1.
    """

    def __init__(
        self,
        cameras: Mapping[str, str],
        files: PictureFiles,
        settings: ArchiveSettings | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._settings = settings or ArchiveSettings()
        if self._settings.keep_days < 1:
            raise ValueError("keep_days must be a whole number of at least 1")
        self._cameras = {name: CameraState(url) for name, url in cameras.items()}
        self._files = files
        self._transport = transport
        self._clock = clock
        # One thread of its own, so a stalled share can't hold the threads the checks use.
        self._io = StorageIO(workers=1, max_in_flight=1)
        self._task: asyncio.Task[None] | None = None
        self._failing: set[str] = set()
        self._look_up: LookUp | None = None

    def start(self) -> None:
        """Start the rounds. Starting twice does nothing."""
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="camera-archive")
            log.info("camera archive: saving the pictures of %d cameras", len(self._cameras))

    async def stop(self) -> None:
        """Stop the rounds. Safe to call twice."""
        task, self._task = self._task, None
        if task is not None:
            _ = task.cancel()
            _ = await asyncio.gather(task, return_exceptions=True)

    def status(self) -> dict[str, Any]:
        """Describe the archive for the API.

        Returns:
            Each camera's state, the time of its last saved picture, and how many were saved since
            the start. Also the flood alerts in effect, and when they were last looked up.
        """
        now, max_age, last = self._clock(), self._settings.max_age, self._look_up
        return {
            "keep_days": self._settings.keep_days,
            "flood_alerts": last.alerts if last else [],
            "flood_alerts_checked_at": _iso(last.served if last else None),
            "cameras": [
                {
                    "id": name,
                    "state": "failed" if name in self._failing else camera.describe(now, max_age),
                    "last_picture_at": _iso(camera.saved_at),
                    "saved": camera.saved,
                }
                for name, camera in self._cameras.items()
            ],
        }

    async def save_pictures(self) -> None:
        """Ask each camera for its picture once, and save the new ones."""
        async with self._client() as client:
            for name, camera in self._cameras.items():
                try:
                    await self._save_one(client, name, camera)
                except Exception as err:  # noqa: BLE001  logged, and the other cameras go on
                    self._failed(name, err)
                else:
                    self._worked(name)

    async def note_alerts(self) -> None:
        """Look up the flood alerts, and add them to the day's record.

        Raises:
            httpx.HTTPError: If the weather service can't be reached or refuses.
            OSError: If the store refuses.
            ValueError: If the reply or the day's record can't be read, or the computer's clock is
                wrong. The look-up would then be noted for another hour or day.
        """
        limits = self._settings
        async with self._client() as client:
            reply = await self._get(client, ALERTS_URL, {}, limits.alerts_bytes)
        served = _header_time(reply.headers, "date")
        now = self._clock().astimezone(UTC)
        if abs(now - served) > limits.max_skew:
            raise ValueError(f"it is {now} by this computer, and {served} by the weather service")
        at = time.monotonic()
        alerts = flood_alerts(json.loads(reply.content or b"null"), limits.office, served)
        _ = await self._store(self._files.note, served.date(), served.hour, alerts)
        self._look_up = LookUp(sorted(alerts), served, at)

    async def clean_up(self) -> date | None:
        """Delete the oldest old day without a flood alert.

        Only one goes at a time, so that a backlog doesn't hold up the rounds of pictures.

        Returns:
            The deleted day, or None if none may go.

        Raises:
            NotReadyError: If the alerts weren't looked up in the last hour, or no picture was
                saved in the last day. Then nothing says that the time is right.
            OSError: If the store refuses, or takes too long.
        """
        limits = self._settings
        now = self._vouched_now()
        saved = [c.saved_at for c in self._cameras.values() if c.saved_at is not None]
        if now is None or not saved or abs(now - max(saved)) > limits.max_age:
            raise NotReadyError
        today, keep_days = now.date(), limits.keep_days
        for day in await self._store(
            self._files.ordinary_days, today, keep_days, limits.most_tried
        ):
            what = f"deleting {day}"
            try:
                gone = await self._io.run(
                    self._files.delete_day, day, today, keep_days, timeout_s=limits.delete_timeout_s
                )
            except TimeoutError:
                raise  # the delete goes on in its thread, so another can't start
            except OSError as err:
                self._failed(what, err)
                continue
            self._worked(what)
            if gone:
                return day
        return None

    def _vouched_now(self) -> datetime | None:
        """Give the time by the weather service's clock, or None without a recent look-up."""
        last = self._look_up
        since = time.monotonic() - last.at if last else 0.0
        if last is None or since > self._settings.trust_s:
            return None
        return last.served + timedelta(seconds=since)

    async def _save_one(self, client: httpx.AsyncClient, name: str, camera: CameraState) -> None:
        """Save a camera's picture if it is new."""
        asked = {"If-None-Match": camera.etag} if camera.etag else {}
        reply = await self._get(client, camera.url, asked, self._settings.picture_bytes)
        if reply.content is None:
            return
        taken = _header_time(reply.headers, "last-modified")
        outcome = None
        if abs(self._clock() - taken) <= self._settings.max_age:
            outcome = await self._store(self._files.save, name, taken, reply.content)
        # Noted only now, so a picture that couldn't be saved is asked for again. So is one that
        # may look old only because the computer's clock is wrong.
        now, etag = self._vouched_now(), reply.headers.get("etag")
        judged = outcome is not None or (
            now is not None and abs(now - self._clock()) <= self._settings.max_skew
        )
        camera.etag = etag if judged and etag and etag.isascii() else None  # others can't be sent
        camera.taken_at, camera.card = taken, outcome is Outcome.CARD
        if outcome in (Outcome.SAVED, Outcome.THERE):
            camera.saved_at = taken
        if outcome is Outcome.SAVED:
            camera.saved += 1

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self._transport, headers=HEADERS, timeout=self._settings.request_timeout_s
        )

    async def _get(
        self, client: httpx.AsyncClient, url: str, headers: dict[str, str], most_bytes: int
    ) -> Reply:
        """Ask for an address and read the answer, within the limits.

        Raises:
            httpx.HTTPError: If it can't be reached or answers with anything but 200 or 304.
            TimeoutError: If it takes too long in all.
            ValueError: If the answer is too large, or is compressed though nobody asked for it.
        """
        async with (
            asyncio.timeout(self._settings.request_timeout_s),
            client.stream("GET", url, headers=headers) as reply,
        ):
            if reply.status_code == httpx.codes.NOT_MODIFIED:
                return Reply(reply.headers, None)
            _ = reply.raise_for_status()
            coding = reply.headers.get("content-encoding", "identity")
            if coding.lower() != "identity":
                raise ValueError(f"the answer is compressed, as {coding!r}")
            content = bytearray()
            async for part in reply.aiter_raw():
                content += part
                if len(content) > most_bytes:
                    raise ValueError(f"the answer is over {most_bytes} bytes")
            return Reply(reply.headers, bytes(content))

    async def _store(self, call: Callable[..., T], *args: object) -> T:
        return await self._io.run(call, *args, timeout_s=self._settings.file_timeout_s)

    def _failed(self, what: str, err: Exception) -> None:
        if what not in self._failing:
            self._failing.add(what)
            log.warning("camera archive: %s failed, and is tried again each round: %r", what, err)

    def _worked(self, what: str) -> None:
        if what in self._failing:
            self._failing.discard(what)
            log.info("camera archive: %s works again", what)

    async def _loop(self) -> None:
        limits = self._settings
        jobs: list[tuple[str, float, Callable[[], Awaitable[object]]]] = [
            ("the round of pictures", limits.pictures_every_s, self.save_pictures),
            ("the flood alerts", limits.alerts_every_s, self.note_alerts),
            ("the clean-up", limits.cleanup_every_s, self.clean_up),
        ]
        started = dict.fromkeys((name for name, _, _ in jobs), float("-inf"))
        while True:  # service loop
            for name, every_s, job in jobs:
                if time.monotonic() - started[name] < every_s:
                    continue
                started[name] = time.monotonic()
                again_soon = False
                try:
                    # Another day may be as old as the deleted one.
                    again_soon = isinstance(await job(), date)
                except NotReadyError:
                    # A day's wait would follow each start without the services.
                    again_soon = True
                except Exception as err:  # noqa: BLE001  logged, and the service goes on
                    self._failed(name, err)
                else:
                    self._worked(name)
                if again_soon:
                    started[name] += limits.pictures_every_s - every_s
            await asyncio.sleep(limits.tick_s)


def build_task(store: Path, marker: str | None, keep_days: int, office: str) -> CameraArchiveTask:
    """Build the task for the cameras in `reference/saved_cameras.json`.

    Args:
        store: The image archive's root.
        marker: The name of the store's marker file, or None for no such test.
        keep_days: Days that all pictures are kept.
        office: The forecast office whose flood alerts count.

    Returns:
        A task that has not been started.

    Raises:
        OSError: If the camera list is missing.
        ValueError: If the list is damaged, or `keep_days` is under 1.
    """
    cameras = json.loads(CAMERA_LIST.read_text(encoding="utf-8"))
    settings = ArchiveSettings(keep_days=keep_days, office=office)
    return CameraArchiveTask(cameras, PictureFiles(store, marker), settings)

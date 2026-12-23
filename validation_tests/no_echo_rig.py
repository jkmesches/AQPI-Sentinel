"""The echo checks on a temp mount with settable clocks, and one turn of the real scheduler."""

from __future__ import annotations

import asyncio
import struct
import zlib
from collections.abc import Iterable
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from no_echo_support import CBAND_SIZE, blank, every, frame, none

import backend.checks  # noqa: F401  registers the checks first, avoiding a circular import
from backend import fs_products
from backend.checks import layer3_echo as echo
from backend.checks.base import Check, CheckResult, utcnow
from backend.no_echo.views import View, Views, load_views
from backend.scheduler import Scheduler

KMUX_SIZE = (693, 693)
XSWR = "XSWR"
XEBY = "XEBY"
STEP = timedelta(minutes=5)
SITES = load_views().sites

IEND_BYTES = 12


def odd_picture(kind: bytes, data: bytes) -> bytes:
    """Draw a valid picture with one malformed chunk after its pixels.

    Pillow raises struct.error on a short cHRM chunk and IndexError on an empty iCCP one, and
    neither of those is an OSError or a ValueError.

    Args:
        kind: The chunk's four-letter type.
        data: What it holds.
    """
    whole = blank(KMUX_SIZE)
    chunk = struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return whole[:-IEND_BYTES] + chunk + whole[-IEND_BYTES:]


def open_views() -> Views:
    """Views with no blocked ground, so a few painted frames decide."""
    view = View(every(), none(), 0.97)
    return Views(SITES, {XSWR: view, XEBY: view}, {})


class Rig:
    """A watch on a temp mount, with hands on its clocks."""

    def __init__(self, alerting: Iterable[str] = ()) -> None:
        self.now = utcnow().replace(second=0, microsecond=0)
        self.tick = 1000.0
        self.alerting = frozenset(alerting)
        self.restart()

    def restart(self) -> None:
        """Start a new process: the same mount and database, and empty memory."""
        self.watch = echo.Watch(
            open_views(),
            frozenset({XSWR, XEBY}),
            self.alerting,
            clock=lambda: self.now,
            ticks=lambda: self.tick,
        )
        self.checks = {name: echo.EchoCheck(name, self.watch) for name in (XSWR, XEBY)}
        self.fleet = echo.EchoFleetCheck(self.watch)

    def put_kmux(self, scan: datetime, content: bytes) -> Path:
        """Publish a KMUX frame."""
        folder = Path(fs_products.plots_dir(echo.KMUX, "Reflectivity", scan))
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"KMUX_Reflectivity_0.5_{scan:%Y%m%d-%H%M%S}.png"
        path.write_bytes(content)
        return path

    def step(self, delta: timedelta = STEP) -> datetime:
        """Move on, by five minutes unless told otherwise."""
        self.now += delta
        self.tick += delta.total_seconds()
        return self.now

    async def publish(self, own: bytes, *, rain: bool = True, radar: str = XSWR) -> None:
        """Publish one set of frames for now."""
        await self.watch.take(radar, self.now, own)
        size = CBAND_SIZE if rain else (60, 60)
        await self.watch.take("CBAND", self.now, frame(size) if rain else blank(size))
        # Straight into the store, since the mount reader has tests of its own.
        if self.watch.frames.wants(echo.KMUX, self.now):
            await self.watch.frames.offer(
                echo.KMUX, self.now, frame(KMUX_SIZE) if rain else blank(KMUX_SIZE)
            )

    async def feed(self, own: bytes, *, rain: bool = True, radar: str = XSWR) -> CheckResult:
        """Publish one set of frames for now, and run one radar's check."""
        await self.publish(own, rain=rain, radar=radar)
        return await self.checks[radar].run(SimpleNamespace(pool=None))


class Recorder:
    """Stands in for the store and the alarm engine, and keeps what each was given."""

    def __init__(self) -> None:
        self.written: list[CheckResult] = []
        self.judged: list[CheckResult] = []

    async def write_check_run(self, result: CheckResult) -> int:
        """Keep a row."""
        self.written.append(result)
        return len(self.written)

    async def evaluate(self, result: CheckResult) -> None:
        """Keep a result the alarm engine would judge."""
        self.judged.append(result)


def scheduler(store: Any, engine: Any, *, pool: object = None) -> Scheduler:  # noqa: ANN401  real or stand-in
    """The production scheduler over a store and an alarm engine."""
    ctx: Any = SimpleNamespace(pool=pool, network=None)
    return Scheduler(store, ctx, engine)


async def turn(loop: Scheduler, check: Check) -> CheckResult:
    """Run one turn of the scheduler's own loop for a check.

    Args:
        loop: The scheduler, whose stop event is cleared again afterward.
        check: The check.

    Returns:
        The result it stored and passed on.
    """
    got: list[CheckResult] = []

    def seen(result: CheckResult) -> None:
        got.append(result)
        loop._stop.set()

    vars(loop)["on_result"] = seen
    await asyncio.wait_for(loop._loop(check), 30)
    loop._stop.clear()
    return got[0]

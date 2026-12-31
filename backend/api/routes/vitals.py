"""Server vitals: the route the servers push to, and the pages' data behind the login.

`POST /api/vitals` takes one server's rows, authorized by that server's own token, and answers with
counts alone. The two `GET` routes name the servers and their disks, and need a signed-in user.
Nothing else in the API gives a server's name or readings.

The routes exist only where SENTINEL_VITALS_SERVERS names a server (see `create_app`).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, TypeVar

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from starlette.requests import ClientDisconnect

from ... import config
from ...vitals import averages, health, store
from ...vitals.message import (
    MAX_MESSAGE_BYTES,
    Message,
    MessageError,
    TooManyRowsError,
    UnknownFormatError,
    parse_message,
)
from ...vitals.servers import Server, find_server
from ..bounded_reads import BoundedReads, ClientGoneError, ReadTimeoutError
from .auth import require_user

log = logging.getLogger(__name__)

T = TypeVar("T")

router = APIRouter(prefix="/api/vitals")
signed_in = APIRouter(prefix="/api/vitals", dependencies=[Depends(require_user)])

MESSAGES_PER_MINUTE = 12
BODY_TIMEOUT_S = 20.0
SAVE_SLOT_WAIT_S = 5.0
SAVE_TIMEOUT_S = 10.0
READ_TIMEOUT_S = 20.0
# Up to this long a plot is drawn from the one-minute rows, and past it from the averages.
MINUTE_PLOT = timedelta(hours=24)
MAX_POINTS = 360
MAX_HOURS = 90 * 24
MAX_BLOCKED = 20

STARTED_AT = datetime.now(UTC)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

_rate = health.MessageRate(MESSAGES_PER_MINUTE, 60.0, time.monotonic)
# Two of the pool's ten connections for the pushes, and two for the pages.
_save_slots = asyncio.Semaphore(2)
_server_turns: dict[int, asyncio.Lock] = {}
_reads = BoundedReads(2)


@router.post("")
async def push(request: Request) -> dict[str, Any]:
    """Store a server's one-minute rows.

    The token is checked before any of the body is read, and the body is read no further than the
    largest message.

    Args:
        request: The request, whose bearer token says which server sent it.

    Returns:
        How many rows were `stored` and already `known`, the `refused` ones with a reason each,
        and the time `now`.
    """
    server = _sender(request)
    wait_s = _rate.take(server.number)
    if wait_s > 0:
        raise HTTPException(429, "too many messages", {"Retry-After": str(int(wait_s) + 1)})
    body = await _body(request)
    received_at = datetime.now(UTC)
    try:
        message = parse_message(body, received_at)
    except UnknownFormatError as err:
        raise HTTPException(409, str(err)) from None
    except TooManyRowsError as err:
        raise HTTPException(413, str(err)) from None
    except MessageError as err:
        raise HTTPException(422, str(err)) from None
    stored = await _save(request.app.state.store.pool, server, message, received_at)
    if message.refused:
        log.info("vitals: %s had %d rows refused", server.label, len(message.refused))
    return {
        "stored": stored,
        "known": len(message.rows) - stored + message.repeated,
        "refused": [{"index": r.index, "t": r.t, "reason": r.reason} for r in message.refused],
        "now": received_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


@signed_in.get("/servers")
async def servers(request: Request) -> dict[str, Any]:
    """List the servers with their newest readings.

    Args:
        request: The request.

    Returns:
        `servers` by number, and `problems` with the entries of the setting that can't be used.
    """
    numbers = [s.number for s in config.VITALS_SERVERS]

    async def read(conn: asyncpg.Connection) -> dict[int, store.Latest]:
        return await store.load_latest(conn, numbers)

    latest = await _read(request, read)
    now = datetime.now(UTC)
    return {
        "now": now.isoformat(),
        "servers": [_describe(s, latest[s.number], now) for s in config.VITALS_SERVERS],
        "problems": list(config.VITALS_PROBLEMS),
    }


@signed_in.get("/servers/{number}/series")
async def series(
    request: Request,
    number: int,
    hours: Annotated[int, Query(ge=1, le=MAX_HOURS)] = 24,
    until: datetime | None = None,
) -> dict[str, Any]:
    """Plot one server's readings over a period.

    Args:
        request: The request.
        number: The server's number.
        hours: The length of the period.
        until: Its end, with a zone. Defaults to now.

    Returns:
        `start`, `step_s`, and `count` for the points, and one entry per reading in `series` with
        its `path`, `mean`, and `peak`. A reading whose name ends in `_total` has its amount per
        minute as the mean and no peak. `blocked` and `boots` list the blocked processes and the
        restarts in the period.
    """
    server = next((s for s in config.VITALS_SERVERS if s.number == number), None)
    if server is None:
        raise HTTPException(404, "no such server")
    if until is not None and until.tzinfo is None:
        raise HTTPException(400, "until needs a zone, e.g. 2026-12-31T00:00:00Z")
    now, span = datetime.now(UTC), timedelta(hours=hours)
    end = min(until, now) if until else now
    if end < _EPOCH + span:
        raise HTTPException(400, "until is too early")
    start = end - span
    minutes = span <= MINUTE_PLOT and start > now - store.KEEP_MINUTES
    base = timedelta(minutes=1) if minutes else averages.BUCKET
    step = base * max(1, -(-span // (base * MAX_POINTS)))
    first = start - (start - _EPOCH) % step
    count = -(-(end - first) // step)

    async def read(conn: asyncpg.Connection) -> list[store.RawSample]:
        return await store.load_samples(conn, number, first, end, minutes=minutes)

    raw = await _read(request, read)
    # A quarter's rows are megabytes of JSON, and decoding them here would hold up the checks.
    plotted = await asyncio.to_thread(_plot, raw, first, step, count)
    return {
        "number": server.number,
        "name": server.name,
        "start": first.isoformat(),
        "end": end.isoformat(),
        "step_s": int(step.total_seconds()),
        "count": count,
        "source": "minutes" if minutes else "averages",
        **plotted,
    }


def _sender(request: Request) -> Server:
    """Return the server whose token the request carries.

    Raises:
        HTTPException: 401 without a token of one of the servers.
    """
    kind, _, token = request.headers.get("authorization", "").partition(" ")
    server = find_server(config.VITALS_SERVERS, token.strip()) if kind.lower() == "bearer" else None
    if server is None:
        raise HTTPException(401, "unknown token", {"WWW-Authenticate": "Bearer"})
    return server


async def _body(request: Request) -> bytes:
    """Read the body, stopping at the size limit and at a deadline.

    Raises:
        HTTPException: 413 past the size limit, and 503 when the body doesn't arrive in time.
    """
    parts = bytearray()
    try:
        async with asyncio.timeout(BODY_TIMEOUT_S):
            async for part in request.stream():
                parts += part
                if len(parts) > MAX_MESSAGE_BYTES:
                    raise HTTPException(413, f"a message is at most {MAX_MESSAGE_BYTES} bytes")
    except TimeoutError:
        raise HTTPException(503, "the message did not arrive in time") from None
    except ClientDisconnect:
        raise HTTPException(400, "the connection closed before the message ended") from None
    return bytes(parts)


async def _save(pool: asyncpg.Pool, server: Server, message: Message, received_at: datetime) -> int:
    """Store a message under the limits on connections and time.

    Raises:
        HTTPException: 503 when the database is busy or down, so that the server tries again, and
            422 when it refuses the data, so that the server sets the message aside instead.
    """
    busy = HTTPException(503, "busy, try again", {"Retry-After": "10"})
    try:
        async with _save_turn(server.number):
            return await _save_in_time(pool, server.number, message, received_at)
    except asyncpg.DataError as err:
        log.warning("vitals: Postgres refused a message from %s: %r", server.label, err)
        raise HTTPException(422, "the rows can't be stored") from None
    except (TimeoutError, OSError, asyncpg.InterfaceError, asyncpg.PostgresError) as err:
        log.warning("vitals: could not store a message from %s: %r", server.label, err)
        raise busy from None


@asynccontextmanager
async def _save_turn(number: int) -> AsyncIterator[None]:
    """Hold one of the save slots, and no more than one per server.

    Two messages from one server would wait for each other in the database with both slots taken.

    Raises:
        TimeoutError: When there is no turn within SAVE_SLOT_WAIT_S.
    """
    async with asyncio.timeout(SAVE_SLOT_WAIT_S) as wait:
        async with _server_turns.setdefault(number, asyncio.Lock()), _save_slots:
            wait.reschedule(None)
            yield


async def _save_in_time(
    pool: asyncpg.Pool, number: int, message: Message, received_at: datetime
) -> int:
    """Store a message, and close its connection when the database does not answer in time.

    A cancel alone is not enough. On a connection that died without a word, asyncpg waits for the
    rollback forever, and the caller's slot would never be free again.

    Raises:
        TimeoutError: After SAVE_TIMEOUT_S.
    """
    held: list[asyncpg.pool.PoolConnectionProxy] = []

    async def work() -> int:
        async with pool.acquire() as conn:
            held.append(conn)
            async with conn.transaction():
                # Postgres may not see that its side was closed. It would then hold the server's
                # lock until TCP gives up, about 2 hours, in a statement or between two.
                _ = await conn.execute(
                    "SELECT set_config('statement_timeout', $1, true),"
                    " set_config('idle_in_transaction_session_timeout', $1, true)",
                    str(int(SAVE_TIMEOUT_S * 1000)),
                )
                return await store.save_message(conn, number, message, received_at)

    task = asyncio.ensure_future(work())
    try:
        _ = await asyncio.wait({task}, timeout=SAVE_TIMEOUT_S)
        if not task.done():
            raise TimeoutError
        return task.result()
    finally:
        if not task.done():
            for conn in held:
                conn.terminate()
            _ = task.cancel()
            _ = await asyncio.wait({task}, timeout=SAVE_TIMEOUT_S)
            if task.done() and not task.cancelled():
                log.debug("vitals: a save that was ended raised %r", task.exception())


async def _read(request: Request, read: Callable[[asyncpg.Connection], Awaitable[T]]) -> T:
    """Run a page's query in one of the pages' slots.

    Raises:
        HTTPException: 503 when the time runs out, 499 when the client left.
    """
    pool = request.app.state.store.pool
    try:
        return await _reads.run(request, pool, read, timeout_s=READ_TIMEOUT_S)
    except ReadTimeoutError as err:
        raise HTTPException(503, f"vitals query: {err}") from err
    except ClientGoneError:
        raise HTTPException(499, "client closed the request") from None


def _describe(server: Server, latest: store.Latest, now: datetime) -> dict[str, Any]:
    newest, contact = latest.newest, latest.contact
    reading = (newest.t, newest.data) if newest else None
    verdict = health.judge(contact, reading, now, STARTED_AT)
    described: dict[str, Any] = {
        "number": server.number,
        "name": server.name,
        "state": verdict.state,
        "summary": verdict.summary,
        "detail": verdict.detail,
        "received_at": contact.received_at.isoformat() if contact else None,
        "clock_offset_s": contact.clock_offset_s if contact else None,
        "script": contact.script if contact else None,
        "first_at": latest.first_at.isoformat() if latest.first_at else None,
        "newest": None,
    }
    if newest:
        described["newest"] = {
            "t": newest.t.isoformat(),
            "n": newest.n,
            "boot_id": newest.boot_id,
            "data": newest.data,
        }
    return described


def _plot(
    raw: list[store.RawSample], start: datetime, step: timedelta, count: int
) -> dict[str, Any]:
    """Decode the rows and spread them over the points."""
    small: list[averages.Sample] = []

    def one_at_a_time() -> Iterator[averages.Sample]:
        # The decoded rows of 90 days would take several hundred MB together.
        for r in raw:
            sample = r.decoded()
            small.append(averages.without_readings(sample))
            yield sample

    series = averages.points(one_at_a_time(), start, step, count)
    return {
        "series": [{"path": list(s.path), "mean": s.mean, "peak": s.peak} for s in series],
        "blocked": [
            {"name": name, "peak": peak, "at": t.isoformat()}
            for name, peak, t in averages.blocked_peaks(small)[:MAX_BLOCKED]
        ],
        "boots": [t.isoformat() for t in averages.boots(small)],
    }

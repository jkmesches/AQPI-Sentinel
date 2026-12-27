"""The Timeline's queries stop when nobody wants them, and leave the pool to the rest of the API.

Run with a database that Sentinel may create its tables in:

    SENTINEL_TEST_DB_URL=postgresql://... python -m pytest validation_tests/test_bounded_reads.py

Without the variable the tests are skipped. The real history routes run in a real server with the
app's kind of middleware, since that middleware sits between a disconnect and the route. A lock on
check_runs holds their queries open for as long as a test needs.
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext, suppress
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from urllib.parse import urlsplit

import asyncpg
import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SENTINEL_DB_URL", "postgresql://unused/unused")

from backend.api.bounded_reads import BoundedReads, ReadTimeoutError  # noqa: E402  path set up above
from backend.api.routes import history  # noqa: E402  path set up above

DSN = os.environ.get("SENTINEL_TEST_DB_URL", "")
needs_db = pytest.mark.skipif(not DSN, reason="SENTINEL_TEST_DB_URL is not set")
GRID = "/api/history/timeline?bucket=1h&limit=2&until=2001-01-01T02:00:00Z"
REPORT = "/api/history/report.csv?bucket=1h&since=2001-01-01T00:00:00Z&until=2001-01-01T02:00:00Z"
# Generous limit for things that should happen within a second or so.
SOON_S = 10.0


class Rig:
    """A running server, its database pool, and a second connection to watch from."""

    def __init__(
        self, base: str, pool: asyncpg.Pool, watch: asyncpg.Connection, schema: str
    ) -> None:
        """Keep the parts a test uses."""
        self.base = base
        self.pool = pool
        self.watch = watch
        self.schema = schema

    async def running(self) -> int:
        """How many of this server's history queries are in the database now."""
        count: int = await self.watch.fetchval(
            "SELECT count(*) FROM pg_stat_activity WHERE state = 'active'"
            " AND application_name = $1 AND query LIKE '%FROM check_runs%'",
            f"{self.schema}-pool",
        )
        return count

    async def until_running(self, wanted: int) -> None:
        """Wait until exactly this many history queries are in the database."""
        async with asyncio.timeout(SOON_S):
            while await self.running() != wanted:  # noqa: ASYNC110  the database has no event for it
                await asyncio.sleep(0.02)

    @asynccontextmanager
    async def runs_locked(self) -> AsyncIterator[None]:
        """Hold a lock that keeps any query on check_runs waiting."""
        # On its own connection, because pg_stat_activity stays as first read
        # for the rest of a transaction.
        holder = await asyncpg.connect(DSN, server_settings={"search_path": self.schema})
        try:
            async with holder.transaction():
                _ = await holder.execute("LOCK TABLE check_runs IN ACCESS EXCLUSIVE MODE")
                yield
        finally:
            await holder.close()

    async def leave_after_asking(self, path: str) -> asyncio.StreamWriter:
        """Send a request on a connection of its own and return the connection."""
        host, port = self.base.removeprefix("http://").split(":")
        _, writer = await asyncio.open_connection(host, int(port))
        writer.write(f"GET {path} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
        await writer.drain()
        return writer


@asynccontextmanager
async def running_server(pool: asyncpg.Pool) -> AsyncIterator[str]:
    """Serve the history routes on a free port and yield the address."""
    app = FastAPI()
    app.state.store = SimpleNamespace(pool=pool)
    app.include_router(history.router)

    async def tag(request: Request, call_next: Callable[..., Awaitable[Response]]) -> Response:
        return await call_next(request)

    app.add_middleware(BaseHTTPMiddleware, dispatch=tag)

    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning", lifespan="off"))
    serving = asyncio.create_task(server.serve())
    async with asyncio.timeout(SOON_S):
        while not server.started:  # noqa: ASYNC110  uvicorn sets a flag
            await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await asyncio.wait_for(serving, SOON_S)


def with_rig(monkeypatch: pytest.MonkeyPatch, test: Callable[[Rig], Awaitable[None]]) -> None:
    """Run a test against a fresh server with two slots and a pool of four.

    The tables go in a schema of the test's own, so its lock and its rows don't reach other tests
    that use the same database at the same time.
    """
    schema = f"zz_bounded_{uuid.uuid4().hex[:12]}"
    tables = (ROOT / "backend/db/schema.sql").read_text()
    # An extension would land in this schema and be dropped with it, and the
    # function it was for has been built in since Postgres 13.
    tables = tables.replace("CREATE EXTENSION", "-- CREATE EXTENSION")

    async def main() -> None:
        watch = await asyncpg.connect(DSN, server_settings={"search_path": schema})
        pool = await asyncpg.create_pool(
            DSN,
            min_size=1,
            max_size=4,
            server_settings={"search_path": schema, "application_name": f"{schema}-pool"},
        )
        monkeypatch.setattr(history, "_GRID_READS", BoundedReads(slots=2))
        try:
            _ = await watch.execute(f"CREATE SCHEMA {schema}")
            _ = await watch.execute(tables)
            async with running_server(pool) as base:
                await test(Rig(base, pool, watch, schema))
        finally:
            await asyncio.wait_for(pool.close(), SOON_S)
            _ = await watch.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            await watch.close()

    asyncio.run(asyncio.wait_for(main(), 50))


@needs_db
@pytest.mark.parametrize("path", [GRID, REPORT])
def test_a_dropped_request_stops_its_query(monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    """The query leaves the database while the lock it waits for is still held."""

    async def test(rig: Rig) -> None:
        async with rig.runs_locked():
            writer = await rig.leave_after_asking(path)
            await rig.until_running(1)
            assert await rig.running() == 1
            writer.close()
            await rig.until_running(0)

    with_rig(monkeypatch, test)


@needs_db
def test_the_grid_leaves_connections_for_everyone_else(monkeypatch: pytest.MonkeyPatch) -> None:
    """Six requests hold two connections, another read is answered, and all six finish."""

    async def test(rig: Rig) -> None:
        async with httpx.AsyncClient(base_url=rig.base, timeout=SOON_S) as client:
            async with rig.runs_locked():
                asked = [asyncio.create_task(client.get(p)) for p in [GRID, REPORT] * 3]
                await rig.until_running(2)
                await asyncio.sleep(0.5)
                assert await rig.running() == 2
                assert await asyncio.wait_for(rig.pool.fetchval("SELECT 1"), 1) == 1
            answers = await asyncio.gather(*asked)
        assert [a.status_code for a in answers] == [200] * 6

    with_rig(monkeypatch, test)


@needs_db
def test_a_request_dropped_in_the_queue_never_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Changing the step several times leaves only the last one to run."""

    async def test(rig: Rig) -> None:
        async with rig.runs_locked():
            held = [await rig.leave_after_asking(GRID) for _ in range(2)]
            await rig.until_running(2)
            queued = [await rig.leave_after_asking(GRID) for _ in range(4)]
            await asyncio.sleep(0.3)
            for writer in [*queued, *held]:
                writer.close()
            await rig.until_running(0)
            await asyncio.sleep(0.5)
            assert await rig.running() == 0
        async with httpx.AsyncClient(base_url=rig.base, timeout=SOON_S) as client:
            assert (await client.get(GRID)).status_code == 200

    with_rig(monkeypatch, test)


@needs_db
def test_a_query_past_its_time_is_stopped_and_frees_its_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Running and queued requests both get a 503, and the next request is served."""
    monkeypatch.setattr(history, "_GRID_TIMEOUT_S", 0.6)

    async def test(rig: Rig) -> None:
        async with httpx.AsyncClient(base_url=rig.base, timeout=SOON_S) as client:
            async with rig.runs_locked():
                began = monotonic()
                answers = await asyncio.gather(*(client.get(GRID) for _ in range(5)))
                # Clocks that started only in a slot would need three turns, 1.8 s.
                assert monotonic() - began < 1.7
                assert [a.status_code for a in answers] == [503] * 5
                assert "0.6 s" in answers[0].json()["detail"]
                await rig.until_running(0)
            assert (await client.get(GRID)).status_code == 200

    with_rig(monkeypatch, test)


@needs_db
def test_the_grid_reads_what_is_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    """The counts and the oldest run come back as they did before the limits."""

    async def test(rig: Rig) -> None:
        at = datetime(2001, 1, 1, 0, 30, tzinfo=UTC)
        for status in ("pass", "fail", "pass"):
            _ = await rig.watch.execute(
                "INSERT INTO check_runs (check_id, target, stage, status, started_at,"
                " finished_at) VALUES ('zz', 'zz-bounded', 'L1', $1, $2, $2)",
                status,
                at,
            )
        async with httpx.AsyncClient(base_url=rig.base, timeout=SOON_S) as client:
            page = (await client.get(GRID)).json()
            report = (await client.get(REPORT)).text
        cell = page["buckets"][1]["cells"]["zz|zz-bounded"]
        assert (cell["status"], cell["n"], cell["n_fail"]) == ("fail", 3, 1)
        assert page["buckets"][0]["cells"] == {}
        assert page["oldest_available"] == at.isoformat()
        assert "L1,zz,zz-bounded,fail,3,1,0,0" in report

    with_rig(monkeypatch, test)


class Present:
    """A request whose client stays."""

    async def receive(self) -> dict[str, str]:
        """Nothing more arrives from the client."""
        await asyncio.Event().wait()  # noqa: PY032  the code under test cancels it
        return {}


def with_pool(test: Callable[[asyncpg.Pool], Awaitable[None]]) -> None:
    """Run a test with a pool of one connection."""

    async def main() -> None:
        async with asyncpg.create_pool(DSN, min_size=1, max_size=1) as pool:
            await test(pool)

    asyncio.run(asyncio.wait_for(main(), 50))


@needs_db
def test_the_database_has_the_same_limit_and_only_for_the_read() -> None:
    """The setting ends with the transaction, before the pool's own reset could hide it."""

    async def test(pool: asyncpg.Pool) -> None:
        used: list[asyncpg.Connection] = []

        async def read(conn: asyncpg.Connection) -> str:
            used.append(conn)
            shown: str = await conn.fetchval("SHOW statement_timeout")
            return shown

        async with pool.acquire() as conn:
            only = SimpleNamespace(acquire=lambda: nullcontext(conn))
            assert await BoundedReads(1).run(Present(), only, read, timeout_s=7.0) == "7s"
            assert used == [conn]
            assert await conn.fetchval("SHOW statement_timeout") == "0"

    with_pool(test)


class Proxy:
    """A relay to the database that can stop answering, refuse newcomers or drop everyone."""

    def __init__(self) -> None:
        """Start as a plain relay."""
        self.flowing = asyncio.Event()
        self.flowing.set()
        self.open: list[asyncio.StreamWriter] = []
        self.tasks: set[asyncio.Task[None]] = set()
        self.server: asyncio.Server | None = None
        self.port = 0

    async def start(self) -> None:
        """Listen on a free port."""
        self.server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    def refuse_newcomers(self) -> None:
        """Stop listening, and keep the connections already made."""
        assert self.server is not None
        self.server.close()

    def cut(self) -> None:
        """Drop all connections."""
        for writer in self.open:
            writer.close()

    def stop(self) -> None:
        """End the relay."""
        self.refuse_newcomers()
        self.cut()
        for task in list(self.tasks):
            _ = task.cancel()

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        target = urlsplit(DSN)
        up_reader, up_writer = await asyncio.open_connection(target.hostname, target.port or 5432)
        self.open += [writer, up_writer]
        for source, sink in ((reader, up_writer), (up_reader, writer)):
            task = asyncio.create_task(self._relay(source, sink))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    async def _relay(self, source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
        with suppress(OSError):
            while data := await source.read(65536):
                _ = await self.flowing.wait()  # noqa: PY032  the test lets it flow or cancels
                sink.write(data)
                await sink.drain()
        sink.close()


def with_proxy(test: Callable[[Proxy, asyncpg.Pool, asyncpg.Pool], Awaitable[None]]) -> None:
    """Run a test with one pool through a proxy and one straight to the database."""

    async def main() -> None:
        proxy = Proxy()
        await proxy.start()
        direct = await asyncpg.create_pool(DSN, min_size=1, max_size=1)
        # Without TLS the cancel is sent in full, and asyncpg then waits for its
        # effect on a connection that is gone. A cut TLS handshake raises instead.
        relayed = await asyncpg.create_pool(
            DSN, host="127.0.0.1", port=proxy.port, ssl=False, min_size=1, max_size=1
        )
        async with AsyncExitStack() as cleanup:
            cleanup.push_async_callback(direct.close)
            cleanup.callback(relayed.terminate)
            cleanup.callback(proxy.stop)
            await test(proxy, relayed, direct)

    asyncio.run(asyncio.wait_for(main(), 50))


@needs_db
def test_a_connection_lost_during_the_cancel_gives_its_slot_back() -> None:
    """The caller is answered on time, and the only slot is usable again soon after."""

    async def test(proxy: Proxy, relayed: asyncpg.Pool, direct: asyncpg.Pool) -> None:
        reads = BoundedReads(1)

        async def read(conn: asyncpg.Connection) -> None:
            proxy.flowing.clear()
            _ = await conn.execute("SELECT pg_sleep(20)")

        began = monotonic()
        with pytest.raises(ReadTimeoutError):
            await reads.run(Present(), relayed, read, timeout_s=0.5)
        assert monotonic() - began < 2.5
        proxy.cut()
        one = await reads.run(Present(), direct, lambda c: c.fetchval("SELECT 1"), timeout_s=SOON_S)
        assert one == 1

    with_proxy(test)


@needs_db
def test_a_refused_cancel_is_still_a_timeout() -> None:
    """The error from the cancel's own connection does not replace the timeout."""

    async def test(proxy: Proxy, relayed: asyncpg.Pool, _direct: asyncpg.Pool) -> None:
        async def read(conn: asyncpg.Connection) -> None:
            proxy.refuse_newcomers()
            _ = await conn.execute("SELECT pg_sleep(20)")

        with pytest.raises(ReadTimeoutError):
            await BoundedReads(1).run(Present(), relayed, read, timeout_s=0.5)

    with_proxy(test)


def test_the_limits_production_runs_with() -> None:
    """Two slots, the browser's 15 s for the grid, and 60 s for the CSV."""
    assert history._GRID_READS._slots._value == 2
    assert (history._GRID_TIMEOUT_S, history._REPORT_TIMEOUT_S) == (15.0, 60.0)
    client = (ROOT / "frontend/src/lib/api.ts").read_text()
    assert "`/api/history/timeline?${p}`, 15000, cancel)" in client


@needs_db
def test_the_database_stops_a_read_whose_cancel_never_arrives() -> None:
    """A statement timeout from the server reads as this module's own timeout."""

    async def read(conn: asyncpg.Connection) -> None:
        _ = await conn.execute("SET LOCAL statement_timeout = 100")
        _ = await conn.execute("SELECT pg_sleep(20)")

    async def test(pool: asyncpg.Pool) -> None:
        with pytest.raises(ReadTimeoutError):
            await BoundedReads(1).run(Present(), pool, read, timeout_s=15.0)

    with_pool(test)


@needs_db
def test_a_failed_read_raises_its_own_error_and_frees_the_slot() -> None:
    """An SQL error is not reported as a timeout, and a write is refused."""

    async def test(pool: asyncpg.Pool) -> None:
        reads = BoundedReads(1)
        with pytest.raises(asyncpg.UndefinedTableError):
            _ = await reads.run(
                Present(), pool, lambda c: c.fetch("SELECT 1 FROM no_such"), timeout_s=5.0
            )
        with pytest.raises(asyncpg.ReadOnlySQLTransactionError):
            _ = await reads.run(
                Present(), pool, lambda c: c.execute("CREATE TABLE zz_no (a int)"), timeout_s=5.0
            )
        one = await reads.run(Present(), pool, lambda c: c.fetchval("SELECT 1"), timeout_s=5.0)
        assert one == 1

    with_pool(test)


@pytest.mark.parametrize("slots", [0, -1])
def test_a_limit_below_one_is_refused(slots: int) -> None:
    """No read could ever run."""
    with pytest.raises(ValueError, match="at least 1"):
        _ = BoundedReads(slots)

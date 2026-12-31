"""Server vitals with a database: pushing, averaging, plotting, cleaning up, and who may read what.

Run with a database that Sentinel may create its tables in:

    SENTINEL_TEST_DB_URL=postgresql://... python -m pytest validation_tests/test_server_vitals_db.py

Without the variable the tests are skipped. They run the whole app without its background tasks, in
a schema of their own that they drop afterward.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import asyncpg
import httpx
import pytest
from fastapi import FastAPI, HTTPException
from starlette.requests import ClientDisconnect

os.environ.setdefault("SENTINEL_DB_URL", "postgresql://unused/unused")

import backend.checks  # noqa: F401  # registers the checks first, avoiding a circular import
from backend import auth, config, retention
from backend.api import app as app_module
from backend.api.bounded_reads import BoundedReads
from backend.api.routes import vitals as routes
from backend.checks.server_vitals import ServerVitalsCheck
from backend.db.store import Store, _init_codecs
from backend.vitals import store as vitals_store
from backend.vitals.averages import MAX_SERIES, average, bucket_of
from backend.vitals.health import MessageRate
from backend.vitals.message import MAX_ROW_BYTES
from backend.vitals.servers import parse_servers

DSN = os.environ.get("SENTINEL_TEST_DB_URL", "")
pytestmark = pytest.mark.skipif(not DSN, reason="SENTINEL_TEST_DB_URL is not set")

SCHEMA_SQL = Path(__file__).resolve().parent.parent / "backend" / "db" / "schema.sql"
ONE = timedelta(minutes=1)
NAMES = ("hidden-alpha", "hidden-beta")
TOKENS = ("token-alpha", "token-beta")


class Rig:
    """The app on a schema of its own, with a client that has no login and one that has."""

    def __init__(
        self,
        app: FastAPI,
        pool: asyncpg.Pool,
        public: httpx.AsyncClient,
        signed: httpx.AsyncClient,
    ) -> None:
        """Keep the parts a test uses."""
        self.app = app
        self.pool = pool
        self.public = public
        self.signed = signed

    async def push(self, *rows: dict[str, Any], who: int = 0, **extra: Any) -> httpx.Response:
        """Send rows as one of the two servers."""
        doc = {"format": 1, "script": "1.0", "sent_at": stamp(datetime.now(UTC)), "rows": rows}
        return await self.public.post(
            "/api/vitals", json={**doc, **extra}, headers=bearer(TOKENS[who])
        )

    async def series(self, number: int = 1, **query: Any) -> dict[str, Any]:
        """Fetch one server's plot, signed in."""
        got = await self.signed.get(f"/api/vitals/servers/{number}/series", params=query)
        assert got.status_code == 200, got.text
        plotted: dict[str, Any] = got.json()
        return plotted


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def stamp(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def this_minute() -> datetime:
    return datetime.now(UTC).replace(second=0, microsecond=0)


def row(t: datetime, load: float = 1.0, **readings: Any) -> dict[str, Any]:
    values = {"values": {"load1": [load, load * 2]}, "net": {"eno1": {"errors_total": 1}}}
    return {"t": stamp(t), "n": 6, "boot_id": "boot-a", **values, **readings}


def with_rig(monkeypatch: pytest.MonkeyPatch, test: Callable[[Rig], Awaitable[None]]) -> None:
    """Run a test against a fresh app and schema."""
    schema = f"zz_vitals_{uuid.uuid4().hex[:12]}"
    tables = SCHEMA_SQL.read_text().replace("CREATE EXTENSION", "-- CREATE EXTENSION")
    setting = ",".join(
        f"{i}:{name}:{hashlib.sha256(token.encode()).hexdigest()}"
        for i, (name, token) in enumerate(zip(NAMES, TOKENS, strict=True), start=1)
    )
    servers, problems = parse_servers(setting)
    assert problems == ()
    for module in (config, app_module, retention):
        monkeypatch.setattr(module, "VITALS_SERVERS", servers)
    monkeypatch.setattr(routes, "_rate", MessageRate(12, 60.0, time.monotonic))

    async def main() -> None:
        monkeypatch.setattr(routes, "_save_slots", asyncio.Semaphore(2))
        monkeypatch.setattr(routes, "_server_turns", {})
        monkeypatch.setattr(routes, "_reads", BoundedReads(2))
        admin = await asyncpg.connect(DSN)
        _ = await admin.execute(f"CREATE SCHEMA {schema}")
        pool = await asyncpg.create_pool(
            DSN,
            min_size=1,
            max_size=5,
            init=_init_codecs,
            server_settings={"search_path": schema, "application_name": schema},
        )
        try:
            _ = await pool.execute(tables)
            user = await pool.fetchval(
                "INSERT INTO users (email, password_hash, role)"
                " VALUES ('u@example.edu', 'x', 'user') RETURNING id"
            )
            session = await auth.create_session(pool, user, user_agent=None, ip=None)
            app = app_module.create_app()
            app.state.store = Store(DSN)
            app.state.store.pool = pool
            transport = httpx.ASGITransport(app=app)
            async with (
                httpx.AsyncClient(transport=transport, base_url="http://test") as public,
                httpx.AsyncClient(
                    transport=transport, base_url="http://test", headers=bearer(session)
                ) as signed,
            ):
                await test(Rig(app, pool, public, signed))
        finally:
            await asyncio.wait_for(pool.close(), 10)
            _ = await admin.execute(f"DROP SCHEMA {schema} CASCADE")
            await admin.close()

    asyncio.run(asyncio.wait_for(main(), 50))


def test_rows_are_stored_once_and_the_first_one_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        t = this_minute()
        got = await rig.push(row(t, 1), row(t - ONE, 2), row(t, 9), row(t + timedelta(hours=1)))
        assert got.status_code == 200
        answer = got.json()
        assert (answer["stored"], answer["known"]) == (2, 1)
        assert answer["refused"] == [
            {"index": 3, "t": stamp(t + timedelta(hours=1)), "reason": "future"}
        ]
        again = (await rig.push(row(t, 5), row(t - 2 * ONE, 3))).json()
        assert (again["stored"], again["known"], again["refused"]) == (1, 1, [])
        loads = await rig.pool.fetch("SELECT readings FROM vitals_minutes ORDER BY t")
        assert [r["readings"]["values"]["load1"][0] for r in loads] == [3, 2, 1]

    with_rig(monkeypatch, test)


def test_a_token_writes_only_its_own_servers_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        t = this_minute()
        # A server's name or number inside the message changes nothing.
        got = await rig.push(row(t, server=1), who=1, server_no=1, server=NAMES[0])
        assert got.json()["stored"] == 1
        assert [r["server_no"] for r in await rig.pool.fetch("SELECT * FROM vitals_minutes")] == [2]

    with_rig(monkeypatch, test)


def test_nobody_else_may_push_and_a_server_may_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        digest = hashlib.sha256(TOKENS[0].encode()).hexdigest()
        session = rig.signed.headers["authorization"]
        for headers in (
            {},
            bearer(""),
            bearer("wrong"),
            bearer(digest),
            {"Authorization": session},
            {"Authorization": TOKENS[0]},
            {"Authorization": f"Basic {TOKENS[0]}"},
            {"Cookie": f"sentinel_session={TOKENS[0]}"},
        ):
            got = await rig.public.post("/api/vitals", content=b"{}", headers=headers)
            assert got.status_code == 401
        for path in ("/api/vitals/servers", "/api/vitals/servers/1/series"):
            for headers in ({}, bearer(TOKENS[0]), bearer("wrong")):
                assert (await rig.public.get(path, headers=headers)).status_code == 401
            assert (await rig.signed.get(path)).status_code == 200

    with_rig(monkeypatch, test)


def test_the_body_of_an_unknown_sender_is_never_read(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        read = 0

        async def endless() -> AsyncIterator[bytes]:
            nonlocal read
            for _ in range(200):
                read += 1
                yield b"x" * 65536
                await asyncio.sleep(0)

        got = await rig.public.post("/api/vitals", content=endless(), headers=bearer("wrong"))
        assert got.status_code == 401
        assert read == 0
        got = await rig.public.post("/api/vitals", content=endless(), headers=bearer(TOKENS[0]))
        assert got.status_code == 413
        assert read <= 6

    with_rig(monkeypatch, test)


def test_the_answers_to_messages_that_cannot_be_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        t = this_minute()
        for content, status in (
            (b"not json", 422),
            (b'{"format": 2, "rows": []}', 409),
            (json.dumps({"format": 1, "rows": [row(t)] * 61}).encode(), 413),
            (b" " * (256 * 1024 + 1), 413),
        ):
            got = await rig.public.post("/api/vitals", content=content, headers=bearer(TOKENS[0]))
            assert got.status_code == status
        exactly = json.dumps({"format": 1, "rows": [row(t)]}).encode().ljust(256 * 1024)
        got = await rig.public.post("/api/vitals", content=exactly, headers=bearer(TOKENS[0]))
        assert got.json()["stored"] == 1

    with_rig(monkeypatch, test)


def test_the_thirteenth_message_in_a_minute_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        assert [(await rig.push()).status_code for _ in range(13)] == [200] * 12 + [429]
        late = await rig.push()
        assert 1 <= int(late.headers["retry-after"]) <= 61
        assert (await rig.push(who=1)).status_code == 200

    with_rig(monkeypatch, test)


def test_a_busy_or_broken_database_asks_the_server_to_try_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def test(rig: Rig) -> None:
        t = this_minute()
        # The pushes after the lock get the real limits, since a loaded machine can need over 1 s.
        with monkeypatch.context() as patch:
            patch.setattr(routes, "SAVE_SLOT_WAIT_S", 0.2)
            patch.setattr(routes, "SAVE_TIMEOUT_S", 1.0)
            async with rig.pool.acquire() as conn, conn.transaction():
                _ = await conn.execute("LOCK TABLE vitals_minutes IN ACCESS EXCLUSIVE MODE")
                got = await asyncio.gather(*(rig.push(row(t), who=i % 2) for i in range(4)))
                assert [g.status_code for g in got] == [503] * 4
                assert all(g.headers["retry-after"] == "10" for g in got)
        after = await rig.push(row(t))
        assert after.status_code == 200, after.text
        assert after.json()["stored"] == 1
        _ = await rig.pool.execute("ALTER TABLE vitals_minutes RENAME TO gone")
        assert (await rig.push(row(t))).status_code == 503

    with_rig(monkeypatch, test)


def test_a_message_without_a_free_slot_is_not_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        monkeypatch.setattr(routes, "SAVE_SLOT_WAIT_S", 0.1)
        monkeypatch.setattr(routes, "_save_slots", asyncio.Semaphore(0))
        assert (await rig.push(row(this_minute()))).status_code == 503
        assert await rig.pool.fetchval("SELECT count(*) FROM vitals_minutes") == 0
        assert routes._save_slots.locked()  # a slot it never had is not given back

    with_rig(monkeypatch, test)


class Wire:
    """A proxy to the database that can go dead without closing its connections."""

    def __init__(self, host: str, port: int) -> None:
        """Set where the database is."""
        self._to = (host, port)
        self._alive = asyncio.Event()  # replaced when the open connections die
        self._pumps: set[asyncio.Task[None]] = set()

    async def join(self, near: asyncio.StreamReader, back: asyncio.StreamWriter) -> None:
        """Carry one connection both ways until its wire is cut."""
        far, out = await asyncio.open_connection(*self._to)
        cut = self._alive

        async def pump(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
            while data := await source.read(65536):  # until the end of the stream
                if not cut.is_set():
                    sink.write(data)
            if not cut.is_set():
                sink.close()

        for ends in ((near, out), (far, back)):
            task = asyncio.create_task(pump(*ends))
            self._pumps.add(task)

    def cut(self) -> None:
        """Lose everything on the open connections, and carry new ones."""
        self._alive.set()
        self._alive = asyncio.Event()

    async def close(self) -> None:
        """End all the pumps."""
        for task in self._pumps:
            _ = task.cancel()
        _ = await asyncio.gather(*self._pumps, return_exceptions=True)


@asynccontextmanager
async def on_a_wire(rig: Rig) -> AsyncIterator[Wire]:
    """Give the app a pool of two connections that go through a Wire."""
    async with rig.pool.acquire() as conn:
        host, port = conn._con._addr
        schema = await conn.fetchval("SELECT current_schema()")
    wire = Wire(host, port)
    server = await asyncio.start_server(wire.join, "127.0.0.1", 0)
    pool = await asyncpg.create_pool(
        DSN,
        host="127.0.0.1",
        port=server.sockets[0].getsockname()[1],
        min_size=2,
        max_size=2,
        init=_init_codecs,
        server_settings={"search_path": schema},
    )
    rig.app.state.store.pool = pool
    try:
        yield wire
    finally:
        rig.app.state.store.pool = rig.pool  # noqa: PY031  no step before the last can raise
        pool.terminate()
        server.close()
        await wire.close()


def test_a_connection_that_dies_without_a_word_costs_one_save(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def test(rig: Rig) -> None:
        async with on_a_wire(rig) as wire:
            assert (await rig.push(row(this_minute()))).status_code == 200
            monkeypatch.setattr(routes, "SAVE_TIMEOUT_S", 2.0)
            wire.cut()
            began = time.monotonic()
            both = await asyncio.gather(*(rig.push(row(this_minute()), who=i) for i in (0, 1)))
            assert [g.status_code for g in both] == [503, 503]
            assert time.monotonic() - began < 6
            monkeypatch.setattr(routes, "SAVE_TIMEOUT_S", 10.0)
            again = await asyncio.gather(*(rig.push(row(this_minute()), who=i) for i in (0, 1)))
            assert [g.status_code for g in again] == [200, 200]

    with_rig(monkeypatch, test)


def test_a_connection_that_dies_during_a_save_does_not_keep_the_servers_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Postgres is left in an open transaction, with nobody to tell it to end."""

    async def test(rig: Rig) -> None:
        whole = vitals_store._average

        async with on_a_wire(rig) as wire:

            async def cut_after(*args: Any) -> None:
                await whole(*args)
                wire.cut()

            monkeypatch.setattr(vitals_store, "_average", cut_after)
            monkeypatch.setattr(routes, "SAVE_TIMEOUT_S", 2.0)
            assert (await rig.push(row(this_minute()))).status_code == 503
            monkeypatch.setattr(vitals_store, "_average", whole)
            monkeypatch.setattr(routes, "SAVE_TIMEOUT_S", 10.0)
            got = await rig.push(row(this_minute()))
            assert (got.status_code, got.json().get("stored")) == (200, 1)

    with_rig(monkeypatch, test)


def test_a_save_given_up_on_ends_in_postgres_too(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        async def waiting() -> int:
            count: int = await rig.pool.fetchval(
                "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
                " AND application_name = current_setting('application_name')"
            )
            return count

        monkeypatch.setattr(routes, "SAVE_TIMEOUT_S", 1.5)
        async with rig.pool.acquire() as conn, conn.transaction():
            _ = await conn.execute("LOCK TABLE vitals_minutes IN ACCESS EXCLUSIVE MODE")
            pushing = asyncio.ensure_future(rig.push(row(this_minute())))
            async with asyncio.timeout(20):
                while not await waiting():  # noqa: ASYNC110  # another process, not an event
                    await asyncio.sleep(0.02)
                assert (await pushing).status_code == 503
                while await waiting():  # noqa: ASYNC110  # another process, not an event
                    await asyncio.sleep(0.05)

    with_rig(monkeypatch, test)


def test_one_server_never_holds_both_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        free, first = asyncio.Event(), asyncio.Event()
        save = vitals_store.save_message

        async def slow(conn: Any, number: int, *rest: Any) -> int:
            if number == 1:
                first.set()
                _ = await asyncio.wait_for(free.wait(), 10)
            return await save(conn, number, *rest)

        monkeypatch.setattr(vitals_store, "save_message", slow)
        two = [asyncio.ensure_future(rig.push(row(this_minute() - i * ONE))) for i in (0, 1)]
        _ = await asyncio.wait_for(first.wait(), 10)
        await asyncio.sleep(0.1)
        assert routes._save_slots._value == 1
        assert (await rig.push(row(this_minute()), who=1)).status_code == 200
        free.set()
        assert [g.status_code for g in await asyncio.gather(*two)] == [200, 200]

    with_rig(monkeypatch, test)


def test_the_averages_are_made_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        used: list[int] = []

        def noted(rows: Any) -> dict[str, object]:
            used.append(threading.get_ident())
            return average(rows)

        monkeypatch.setattr(vitals_store, "average", noted)
        assert (await rig.push(row(this_minute()))).status_code == 200
        assert len(used) == 1
        assert used[0] != threading.get_ident()

    with_rig(monkeypatch, test)


def test_a_server_whose_rows_are_all_refused_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        async def since() -> datetime | None:
            found: datetime | None = await rig.pool.fetchval(
                "SELECT refused_since FROM vitals_contact WHERE server_no = 1"
            )
            return found

        t = this_minute()
        bad = row(t, values={"a": None})
        assert (await rig.push(bad)).status_code == 200
        began = await since()
        assert began is not None
        assert (await rig.push(bad)).status_code == 200
        assert (await rig.push()).status_code == 200  # a message without rows says nothing new
        assert await since() == began
        _ = await rig.pool.execute(
            "UPDATE vitals_contact SET refused_since = now() - interval '11 minutes'"
        )
        (first, _) = (await rig.signed.get("/api/vitals/servers")).json()["servers"]
        assert (first["state"], first["summary"]) == ("warn", "its readings can't be stored")
        assert (await rig.push(bad, row(t - ONE))).status_code == 200
        assert await since() is None

    with_rig(monkeypatch, test)


def test_a_client_that_leaves_ends_its_save(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        async with rig.pool.acquire() as conn, conn.transaction():
            _ = await conn.execute("LOCK TABLE vitals_minutes IN ACCESS EXCLUSIVE MODE")
            pushing = asyncio.ensure_future(rig.push(row(this_minute())))
            await asyncio.sleep(0.5)
            _ = pushing.cancel()
            _ = await asyncio.wait({pushing}, timeout=5)
            assert pushing.cancelled()
        assert routes._save_slots._value == 2
        assert (await rig.push(row(this_minute()))).json()["stored"] == 1

    with_rig(monkeypatch, test)


def test_a_disconnect_during_the_body_is_no_error_of_ours() -> None:
    class Gone:
        async def stream(self) -> AsyncIterator[bytes]:
            yield b"{"
            raise ClientDisconnect

    with pytest.raises(HTTPException) as caught:
        _ = asyncio.run(routes._body(Gone()))
    assert caught.value.status_code == 400


def test_rows_with_ever_new_names_make_a_plot_of_limited_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def test(rig: Rig) -> None:
        t = this_minute()
        for part in range(4):
            rows = [
                row(t - (part * 15 + i) * ONE, x={f"n{part}_{i}_{k}": 1 for k in range(900)})
                for i in range(15)
            ]
            assert (await rig.push(*rows)).json()["stored"] == 15
        for hours in (1, 48):
            assert len((await rig.series(hours=hours))["series"]) == MAX_SERIES
        largest = await rig.pool.fetchval("SELECT max(length(readings::text)) FROM vitals_10min")
        assert largest < 2 * MAX_ROW_BYTES

    with_rig(monkeypatch, test)


def test_an_average_has_the_newest_boot(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        t = bucket_of(this_minute()) - timedelta(hours=1)
        rows = [row(t, boot_id="old"), row(t + ONE, boot_id="new")]
        assert (await rig.push(*reversed(rows))).json()["stored"] == 2
        assert await rig.pool.fetchval("SELECT boot_id FROM vitals_10min") == "new"

    with_rig(monkeypatch, test)


def test_an_old_short_plot_comes_from_the_averages(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        edge = datetime.now(UTC) - vitals_store.KEEP_MINUTES + timedelta(hours=1)
        for shift, source in ((timedelta(minutes=5), "minutes"), (-ONE, "averages")):
            got = await rig.series(hours=1, until=stamp(edge + shift))
            assert got["source"] == source

    with_rig(monkeypatch, test)


def test_a_failed_cleanup_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        async def fail(*_: object) -> int:
            raise OSError("gone")

        monkeypatch.setattr(retention, "delete_old_minutes", fail)
        settings = SimpleNamespace(db_retention_days=None, archive_retention_days=None)
        done = await retention.run_once(rig.pool, settings=settings, now=datetime.now(UTC))
        assert done == [{"table": "vitals_minutes", "error": "gone"}]

    with_rig(monkeypatch, test)


def test_data_the_database_refuses_is_not_asked_for_again(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        async def refuse(*_: object) -> int:
            raise asyncpg.DataError("no")

        with monkeypatch.context() as patch:
            patch.setattr(vitals_store, "save_message", refuse)
            for _ in range(3):  # more often than there are slots, so each must be given back
                assert (await rig.push(row(this_minute()))).status_code == 422
        assert (await rig.push(row(this_minute()))).json()["stored"] == 1

    with_rig(monkeypatch, test)


def test_a_body_that_stops_arriving_is_given_up_on(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        monkeypatch.setattr(routes, "BODY_TIMEOUT_S", 0.2)

        async def stalls() -> AsyncIterator[bytes]:
            yield b'{"format": 1,'
            await asyncio.sleep(5)

        began = time.monotonic()
        got = await rig.public.post("/api/vitals", content=stalls(), headers=bearer(TOKENS[0]))
        assert got.status_code == 503
        assert time.monotonic() - began < 3

    with_rig(monkeypatch, test)


def test_a_page_query_past_its_time_is_a_503(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        monkeypatch.setattr(routes, "READ_TIMEOUT_S", 0.3)
        async with rig.pool.acquire() as conn, conn.transaction():
            _ = await conn.execute("LOCK TABLE vitals_contact IN ACCESS EXCLUSIVE MODE")
            assert (await rig.signed.get("/api/vitals/servers")).status_code == 503
        assert (await rig.signed.get("/api/vitals/servers")).status_code == 200

    with_rig(monkeypatch, test)


def test_a_failed_save_leaves_nothing_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        _ = await rig.pool.execute("ALTER TABLE vitals_contact RENAME TO gone")
        assert (await rig.push(row(this_minute()))).status_code == 503
        for table in ("vitals_minutes", "vitals_10min"):
            assert await rig.pool.fetchval(f"SELECT count(*) FROM {table}") == 0  # noqa: S608  fixed names

    with_rig(monkeypatch, test)


def test_averages_always_match_their_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rows sent out of order, in pieces, and at the same time end in the same averages."""

    async def test(rig: Rig) -> None:
        start = bucket_of(this_minute()) - timedelta(hours=2)
        rows = [row(start + i * ONE, load=i) for i in range(40)]
        pieces = [rows[i::8] for i in range(8)]
        got = await asyncio.gather(*(rig.push(*piece) for piece in pieces))
        assert [g.status_code for g in got] == [200] * 8
        tens = await rig.pool.fetch("SELECT * FROM vitals_10min ORDER BY t")
        assert [r["t"] for r in tens] == [start + i * 10 * ONE for i in range(4)]
        assert [(r["n"], r["minutes"]) for r in tens] == [(60, 10)] * 4
        assert [r["readings"]["values"]["load1"] for r in tens] == [
            [i * 10 + 4.5, (i * 10 + 9) * 2] for i in range(4)
        ]
        assert [r["readings"]["net"]["eno1"]["errors_total"] for r in tens] == [10] * 4

    with_rig(monkeypatch, test)


def test_a_plot_has_the_same_shape_from_minutes_and_from_averages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def test(rig: Rig) -> None:
        t = this_minute() - ONE
        blocked = {"blocked_names": {"find": 3}, "failed_units": ["x.service"]}
        rows = [row(t - i * ONE, load=2.0, **blocked) for i in range(60)]
        assert (await rig.push(*rows)).json()["stored"] == 60
        for hours, source, step_s in (
            (1, "minutes", 60),
            (24, "minutes", 240),
            (48, "averages", 600),
        ):
            got = await rig.series(hours=hours)
            assert (got["source"], got["step_s"], got["name"]) == (source, step_s, NAMES[0])
            assert got["count"] <= 361
            by_path = {tuple(s["path"]): s for s in got["series"]}
            assert set(by_path) == {("values", "load1"), ("net", "eno1", "errors_total")}
            load, errors = by_path["values", "load1"], by_path["net", "eno1", "errors_total"]
            assert len(load["mean"]) == len(load["peak"]) == got["count"]
            assert {v for v in load["mean"] if v is not None} == {2.0}
            assert {v for v in load["peak"] if v is not None} == {4.0}
            assert {v for v in errors["mean"] if v is not None} == {1.0}
            assert got["blocked"][0]["name"] == "find"
        assert (await rig.series(number=2))["series"] == []

    with_rig(monkeypatch, test)


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/api/vitals/servers/3/series", 404),
        ("/api/vitals/servers/x/series", 422),
        ("/api/vitals/servers/1/series?hours=0", 422),
        ("/api/vitals/servers/1/series?hours=2161", 422),
        ("/api/vitals/servers/1/series?hours=2160", 200),
        ("/api/vitals/servers/1/series?until=2026-12-31T00:00:00", 400),
        ("/api/vitals/servers/1/series?until=0001-01-01T00:00:00Z", 400),
        ("/api/vitals/servers/1/series?until=1970-01-02T00:00:00Z", 200),
        ("/api/vitals/servers/1/series?until=9999-12-31T00:00:00Z", 200),
        ("/api/vitals/servers/1/series?until=soon", 422),
    ],
)
def test_the_limits_on_a_plot(monkeypatch: pytest.MonkeyPatch, path: str, status: int) -> None:
    async def test(rig: Rig) -> None:
        assert (await rig.signed.get(path)).status_code == status

    with_rig(monkeypatch, test)


def test_the_list_describes_each_server(monkeypatch: pytest.MonkeyPatch) -> None:
    async def test(rig: Rig) -> None:
        t = this_minute() - ONE
        full: dict[str, Any] = {"filesystems": {"/data": {"used_pct": 96.0}}}
        sent = datetime.now(UTC) + timedelta(seconds=90)
        assert (await rig.push(row(t, **full), sent_at=stamp(sent))).status_code == 200
        got = (await rig.signed.get("/api/vitals/servers")).json()
        first, second = got["servers"]
        assert (first["name"], first["state"], first["detail"]) == (
            NAMES[0],
            "fail",
            "/data used 96.0%",
        )
        assert 85 < first["clock_offset_s"] < 95
        assert first["newest"]["data"]["filesystems"] == full["filesystems"]
        assert first["first_at"] is not None
        assert (second["name"], second["state"], second["newest"]) == (NAMES[1], "skip", None)

    with_rig(monkeypatch, test)


def test_the_cleanup_deletes_old_minutes_and_keeps_their_averages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def test(rig: Rig) -> None:
        now = this_minute()
        cutoff = now - vitals_store.KEEP_MINUTES
        _ = await rig.pool.execute(
            "INSERT INTO vitals_contact (server_no, received_at, script)"
            " SELECT s, now(), '' FROM generate_series(1, 4) s"
        )
        times = [cutoff - i * ONE for i in range(1, 8)] + [cutoff, now]
        for table, extra in (("vitals_minutes", ""), ("vitals_10min", ", minutes")):
            value = ", 1" if extra else ""
            _ = await rig.pool.execute(
                f"INSERT INTO {table} (server_no, t, n, readings{extra})"  # noqa: S608  fixed names
                f" SELECT s, t, 6, '{{}}'{value}"
                " FROM unnest($1::timestamptz[]) t, generate_series(1, 4) s",
                times,
            )
        monkeypatch.setattr(retention, "CHUNK", 3)
        settings = SimpleNamespace(db_retention_days=None, archive_retention_days=None)
        done = await retention.run_once(rig.pool, settings=settings, now=now)
        assert done == [{"table": "vitals_minutes", "rows": 28}]
        kept = await rig.pool.fetch("SELECT DISTINCT t FROM vitals_minutes ORDER BY t")
        assert [r["t"] for r in kept] == [cutoff, now]
        assert await rig.pool.fetchval("SELECT count(*) FROM vitals_10min") == 36

    with_rig(monkeypatch, test)


PUBLIC_PATHS = (
    "/api/version",
    "/api/openapi.json",
    "/api/status",
    "/api/checks",
    "/api/checks/servers.vitals.1/latest",
    "/api/checks/servers.vitals.1/history",
    "/api/checks/servers.vitals.1/metrics?metric=used_pct",
    "/api/checks/-/metrics_recent",
    "/api/alarms",
    "/api/alarms/1",
    "/api/history/alarms",
    "/api/history/checks",
    "/api/history/timeline?bucket=1h",
    "/api/history/report.csv?bucket=1h",
    "/api/history/runs?check_id=servers.vitals.1",
    "/api/history/export.csv",
    "/api/_debug/stats",
    "/api/report/daily",
    "/api/vitals/servers",
    "/api/vitals/servers/1/series",
)


def test_no_public_route_gives_a_name_or_a_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fill a failing server's rows with marked words, and look for them in all public answers."""

    async def test(rig: Rig) -> None:
        t = this_minute() - ONE
        marked = {
            "boot_id": "hidden-boot",
            "filesystems": {"/hidden-mount": {"used_pct": 98.7}},
            "nfs": {"/hidden-nfs": {"rtt_ms": [1, 2]}},
            "blocked_names": {"hidden-job": 3},
            "failed_units": ["hidden.service"],
        }
        assert (await rig.push({**row(t), **marked})).json()["stored"] == 1
        store = Store(DSN)
        store.pool = rig.pool
        for server in config.VITALS_SERVERS:
            check = ServerVitalsCheck(server)
            result = await check.run(SimpleNamespace(pool=rig.pool))  # type: ignore[arg-type]  # only the pool is used
            _ = await store.write_check_run(result)
            if result.status == "fail":
                _ = await store.open_alarm(
                    check_id=result.check_id,
                    target=result.target,
                    stage=result.stage,
                    severity="warn",
                    opened_at=result.finished_at,
                    suppressed_by=None,
                    message=result.summary,
                    payload={"status_at_open": "fail", "result_payload": result.payload},
                )
        seen = ""
        for path in PUBLIC_PATHS:
            answer = await rig.public.get(path)
            assert answer.status_code != 500, path
            text = answer.text + str(answer.headers)
            for secret in ("hidden", "98.7", *TOKENS):
                assert secret not in text, f"{path} gives {secret}"
            seen += text
        # The generic rows are there, which shows the answers held something to look through.
        assert "Server 1" in seen
        assert "a disk is almost full" in seen
        assert "hidden-mount" in (await rig.signed.get("/api/vitals/servers")).text

    with_rig(monkeypatch, test)


def test_the_routes_do_not_exist_without_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_module, "VITALS_SERVERS", ())
    paths = {getattr(r, "path", "") for r in app_module.create_app().routes}
    assert not any(p.startswith("/api/vitals") for p in paths)


def test_a_quarter_of_averages_is_plotted_without_holding_up_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def test(rig: Rig) -> None:
        reading = {
            "values": {f"value{i}": [i, i + 1] for i in range(20)},
            "nfs": {f"/m{i}": {f"r{j}": [j, j + 1] for j in range(5)} for i in range(6)},
        }
        _ = await rig.pool.execute(
            "INSERT INTO vitals_10min (server_no, t, n, minutes, readings) SELECT 1, t, 60, 10, $1"
            " FROM generate_series(now() - interval '90 days', now(), interval '10 min') t",
            reading,
        )
        slowest = 0.0

        async def beat() -> None:
            nonlocal slowest
            while True:  # service loop, cancelled below
                began = time.monotonic()
                await asyncio.sleep(0.01)
                slowest = max(slowest, time.monotonic() - began)

        beating = asyncio.create_task(beat())
        began = time.monotonic()
        got = await rig.series(hours=2160)
        took = time.monotonic() - began
        _ = beating.cancel()
        assert len(got["series"]) == 50
        assert got["count"] <= 361
        print(f"90 days: {took:.2f} s, loop held at most {slowest:.3f} s")
        assert took < 15
        assert slowest < 1

    with_rig(monkeypatch, test)

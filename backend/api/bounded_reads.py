"""Database reads that are slow enough to need limits.

A read here waits for one of a few slots, stops at a deadline, and stops when its client goes away.
Without these limits an abandoned request keeps its connection until the query ends, and a few of
them can hold the whole pool while the rest of the API waits.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, TypeVar

import asyncpg

if TYPE_CHECKING:
    from fastapi import Request

log = logging.getLogger(__name__)

T = TypeVar("T")


class ClientGoneError(Exception):
    """The client closed its connection before the read finished."""


class ReadTimeoutError(Exception):
    """The deadline passed while the read was waiting for a slot or running."""


async def _wait_for_disconnect(request: Request) -> None:
    """Return once the client has closed its connection."""
    # Not request.is_disconnected(), which never sees a disconnect behind an
    # `@app.middleware("http")` function (Starlette 1.0): it asks for a message
    # that is ready at once, and that middleware always has to wait for one.
    while (await request.receive())["type"] != "http.disconnect":
        pass


class BoundedReads:
    """A limit on how many pool connections a group of reads may hold at once."""

    def __init__(self, slots: int) -> None:
        """Set the limit.

        Args:
            slots: The most reads that may hold a connection at once, at least 1.

        Raises:
            ValueError: If slots is below 1.
        """
        if slots < 1:
            raise ValueError(f"slots must be at least 1, got {slots}")
        self._slots = asyncio.Semaphore(slots)
        # Reads being ended after their request was answered. The loop keeps
        # only weak references to tasks.
        self._ending: set[asyncio.Task[None]] = set()

    async def run(
        self,
        request: Request,
        pool: asyncpg.Pool,
        read: Callable[[asyncpg.Connection], Awaitable[T]],
        *,
        timeout_s: float,
    ) -> T:
        """Run a read, and cancel it in the database when it is no longer wanted.

        The caller gets its answer at the deadline even when the database does
        not respond. The read keeps its slot until its connection is free.

        Args:
            request: The request the read answers, watched for a disconnect.
            pool: The pool to take one connection from.
            read: The read, given a connection inside a read-only transaction.
            timeout_s: Seconds allowed for the wait and the read together.

        Returns:
            What the read returned.

        Raises:
            ClientGoneError: If the client disconnected first.
            ReadTimeoutError: If the deadline passed first.
        """
        work = asyncio.ensure_future(self._read(pool, read, timeout_s))
        gone = asyncio.ensure_future(_wait_for_disconnect(request))
        past_deadline = False
        try:
            # The read ends itself at timeout_s, so the extra second is used only
            # when the database does not acknowledge the cancel.
            _ = await asyncio.wait(
                {work, gone}, timeout=timeout_s + 1, return_when=asyncio.FIRST_COMPLETED
            )
            if work.done():
                return work.result()
            if gone.done():
                gone.result()
                raise ClientGoneError
            past_deadline = True
            raise ReadTimeoutError(f"no answer within {timeout_s:g} s")
        finally:
            _ = gone.cancel()
            if not work.done():
                # A read past its deadline has cancelled itself. Another cancel
                # now would free its slot while the query may still be running.
                if not past_deadline:
                    _ = work.cancel()
                ending = asyncio.ensure_future(self._end(work, timeout_s))
                self._ending.add(ending)
                ending.add_done_callback(self._ending.discard)

    @staticmethod
    async def _end(work: asyncio.Future[T], timeout_s: float) -> None:
        """Wait for a cancelled read to let go of its connection and slot."""
        # The server's statement_timeout ends a live query within timeout_s. A
        # read still waiting after that has lost its connection, and asyncpg 0.31
        # then waits for the cancel forever unless it is cancelled again.
        _, waiting = await asyncio.wait({work}, timeout=timeout_s)
        if waiting:
            log.warning("a history read did not end within %g s of its cancel", timeout_s)
            _ = work.cancel()
            _ = await asyncio.wait({work}, timeout=timeout_s)
        if work.done() and not work.cancelled() and (error := work.exception()):
            log.debug("a cancelled history read ended with %r", error)

    async def _read(
        self,
        pool: asyncpg.Pool,
        read: Callable[[asyncpg.Connection], Awaitable[T]],
        timeout_s: float,
    ) -> T:
        """Wait for a slot and run the read under both timeouts."""
        limit = asyncio.timeout(timeout_s)
        try:
            async with (
                limit,
                self._slots,
                pool.acquire() as conn,
                conn.transaction(readonly=True),
            ):
                # The database's own limit still ends the query if the cancel
                # request asyncpg sends is lost. `true` keeps it to this transaction.
                _ = await conn.execute(
                    "SELECT set_config('statement_timeout', $1, true)",
                    str(int(timeout_s * 1000)),
                )
                return await read(conn)
        except (TimeoutError, asyncpg.QueryCanceledError) as e:
            raise ReadTimeoutError(f"no answer within {timeout_s:g} s") from e
        except (OSError, asyncpg.InterfaceError, asyncpg.PostgresError) as e:
            # A cancel that can't reach the database raises its own error here
            # in place of the timeout that sent it.
            if limit.expired():
                raise ReadTimeoutError(f"no answer within {timeout_s:g} s") from e
            raise

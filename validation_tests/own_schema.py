"""A schema of its own for a test, so copies of it can run at once on one database."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg

_EXTENSION_LOCK = 26123101


def dsn_of(dsn: str, schema: str) -> str:
    """Return a connection string whose tables are looked up and created in `schema`."""
    return f"{dsn}{'&' if '?' in dsn else '?'}search_path={schema}"


@asynccontextmanager
async def own_schema(dsn: str) -> AsyncIterator[str]:
    """Make an empty schema, and drop it with everything in it afterward.

    Args:
        dsn: The test database, without a search_path.

    Yields:
        The schema's name, to use with `dsn_of`.
    """
    schema = f"zz_test_{uuid.uuid4().hex[:12]}"
    admin = await asyncpg.connect(dsn)
    try:
        async with admin.transaction():
            # schema.sql makes the extension, which belongs to the whole database. Two copies
            # making it at once collide, and one inside the schema would be dropped with it.
            _ = await admin.execute("SELECT pg_advisory_xact_lock($1)", _EXTENSION_LOCK)
            _ = await admin.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto SCHEMA public")
        _ = await admin.execute(f"CREATE SCHEMA {schema}")
        try:
            yield schema
        finally:
            _ = await admin.execute(f"DROP SCHEMA {schema} CASCADE")
    finally:
        await admin.close()

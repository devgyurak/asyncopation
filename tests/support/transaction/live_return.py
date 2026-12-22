"""The driver's return contract (ADR-0003 Decision 7 amendment, relied on by ADR-0011 Decision 9):
a connection returned to the pool while a transaction is open or failed is rolled back - or
discarded when that rollback fails or is cancelled - before any later borrower gets it, and the
next borrower starts in autocommit with no open stream.

Driver-level: an opened ``PostgresDriver`` with a pool of one connection (the ``single_driver``
fixture of ``tests/integration/drivers``), so the next borrower is the returned connection (or its
replacement). Every function only *observes* and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from typing import Any

from tests.support.drivers import in_transaction, insert_named, scratch_count, scratch_rows
from tests.support.drivers.probes import backend_pid, client_of, same_open_client
from tests.support.executors.ops import raised_by
from tests.support.transaction.live_cancel import gated
from tests.support.transaction.live_sql import first_of


@dataclass(frozen=True)
class NextBorrower:
    left_with: str
    rows_seen: list[Any]
    in_transaction: bool
    open_cursors: int
    committed: int
    same_backend: bool
    body_error: BaseException | None
    same_client: bool


async def _open_cursor_count(conn: Any) -> int:
    rows = await conn.fetch_all("SELECT count(*) FROM pg_cursors", None)
    return rows[0][0]


async def _leave(conn: Any, table: str, how: str) -> int:
    """Begin and write, then leave as `how` says; the transaction's server pid (read inside it,
    so behind a transaction pooler too)."""
    await conn.begin()
    await insert_named(conn, table, "a")
    pid = await backend_pid(conn)
    if how == "failed":
        with contextlib.suppress(Exception):
            await conn.fetch_all("SELECT 1/0", None)
    elif how == "stream":
        manager = conn.stream(f"SELECT name FROM {table}", None, 1)
        chunks = await manager.__aenter__()
        await anext(chunks)
    return pid


async def return_inside_transaction(driver: Any, table: str, how: str) -> NextBorrower:
    """Begin, write, then leave the borrow with the transaction ``open``, ``failed`` (a statement
    error inside it) or with a ``stream`` still open; the next borrower looks around."""

    async def first() -> tuple[int, Any]:
        async with driver.connection() as conn:
            return await _leave(conn, table, how), client_of(conn)

    pid_before, client = await first()
    async with driver.connection() as conn:
        rows = await scratch_rows(conn, table)
        inside = await in_transaction(conn)
        cursors = await _open_cursor_count(conn)
        pid_after = await backend_pid(conn)
        same_client = same_open_client(conn, client)
    return NextBorrower(
        how,
        rows,
        inside,
        cursors,
        await scratch_count(table),
        pid_before == pid_after,
        None,
        same_client,
    )


async def return_with_cancelled_reset(driver: Any, table: str) -> NextBorrower:
    """The reset's own ROLLBACK is cancelled (a second cancellation while the borrow returns its
    connection): the connection is discarded, and the next borrower gets a fresh one in
    autocommit that does not see the write."""
    import psycopg

    def resetting(connection: Any, *args: Any) -> bool:
        return not connection.autocommit

    seen: dict[str, Any] = {"pid": None, "client": None}
    entered = asyncio.Event()

    async def first() -> None:
        async with driver.connection() as conn:
            seen["client"] = client_of(conn)
            await conn.begin()
            await insert_named(conn, table, "a")
            seen["pid"] = await backend_pid(conn)  # inside the transaction: its server
            entered.set()
            await asyncio.Event().wait()  # cancelled here; the reset then hits the gate

    with gated(psycopg.AsyncConnection, "rollback", resetting, hold=True) as gate:
        task = asyncio.create_task(first())
        await first_of(entered, task)
        task.cancel()
        await first_of(gate.reached, task)
        task.cancel()
        body_error = await raised_by(task)
    async with driver.connection() as conn:
        rows = await scratch_rows(conn, table)
        inside = await in_transaction(conn)
        cursors = await _open_cursor_count(conn)
        pid_after = await backend_pid(conn)
        same_client = same_open_client(conn, seen["client"])
    return NextBorrower(
        "cancelled-reset",
        rows,
        inside,
        cursors,
        await scratch_count(table),
        seen["pid"] == pid_after,
        body_error,
        same_client,
    )

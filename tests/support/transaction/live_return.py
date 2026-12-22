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
from tests.support.drivers.probes import backend_pid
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


async def _open_cursor_count(conn: Any) -> int:
    rows = await conn.fetch_all("SELECT count(*) FROM pg_cursors", None)
    return rows[0][0]


async def _leave(conn: Any, table: str, how: str) -> None:
    await conn.begin()
    await insert_named(conn, table, "a")
    if how == "failed":
        with contextlib.suppress(Exception):
            await conn.fetch_all("SELECT 1/0", None)
    elif how == "stream":
        manager = conn.stream(f"SELECT name FROM {table}", None, 1)
        chunks = await manager.__aenter__()
        await anext(chunks)


async def return_inside_transaction(driver: Any, table: str, how: str) -> NextBorrower:
    """Begin, write, then leave the borrow with the transaction ``open``, ``failed`` (a statement
    error inside it) or with a ``stream`` still open; the next borrower looks around."""

    async def first() -> int:
        async with driver.connection() as conn:
            pid = await backend_pid(conn)
            await _leave(conn, table, how)
            return pid

    pid_before = await first()
    async with driver.connection() as conn:
        rows = await scratch_rows(conn, table)
        inside = await in_transaction(conn)
        cursors = await _open_cursor_count(conn)
        pid_after = await backend_pid(conn)
    return NextBorrower(
        how, rows, inside, cursors, await scratch_count(table), pid_before == pid_after, None
    )


async def return_with_cancelled_reset(driver: Any, table: str) -> NextBorrower:
    """The reset's own ROLLBACK is cancelled (a second cancellation while the borrow returns its
    connection): the connection is discarded, and the next borrower gets a fresh one in
    autocommit that does not see the write."""
    import psycopg

    def resetting(connection: Any, *args: Any) -> bool:
        return not connection.autocommit

    seen: dict[str, Any] = {"pid": None}
    entered = asyncio.Event()

    async def first() -> None:
        async with driver.connection() as conn:
            seen["pid"] = await backend_pid(conn)
            await conn.begin()
            await insert_named(conn, table, "a")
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
    return NextBorrower(
        "cancelled-reset",
        rows,
        inside,
        cursors,
        await scratch_count(table),
        seen["pid"] == pid_after,
        body_error,
    )

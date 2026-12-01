"""Driver-contract scenario against the PostgreSQL driver (see `tests/integration/drivers`)."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any

from tests.support.aio import wait_until
from tests.support.drivers.admin import admin_scalar, backend_ends, backend_exists, settled_stats
from tests.support.drivers.probes import backend_pid, client_of, in_transaction, same_open_client
from tests.support.executors.ops import raised_by

SLEEP = 30


@dataclass(frozen=True)
class CancelAndRollback:
    cancelled: bool
    rollback_error: BaseException | None
    backend_ended: bool
    old_pid: int
    fresh_pid: int
    same_client: bool
    """The next borrow got the same client connection, still open (the driver kept it)."""


async def _backend_gone_after_borrow(driver: Any, pid: int, *, expect_gone: bool) -> bool:
    """Whether the backend is gone once the borrow ended. A discarded connection is closed in the
    background, so that case polls until it is gone; a connection that stays is looked at once the
    pool has taken it back (no fixed wait for something that must not happen)."""
    if expect_gone:
        return await backend_ends(pid)
    await settled_stats(driver, min_idle=1)
    return not await backend_exists(pid)


async def _running_statement(marker: str) -> int:
    """The server pid of the statement tagged `marker`, read from `pg_stat_activity` once it runs:
    the backend the measured statement itself uses (behind a transaction pooler an earlier
    statement of the same borrow may have used another one, issue #89)."""
    seen: list[int] = []

    async def running() -> bool:
        seen.append(
            await admin_scalar(
                "SELECT coalesce(min(pid), 0) FROM pg_stat_activity "
                "WHERE query LIKE %s AND pid <> pg_backend_pid() AND state = 'active'",
                (f"%{marker}%",),
            )
        )
        return seen[-1] != 0

    await wait_until(running)
    return seen[-1]


def _contract_marker(kind: str) -> str:
    return f"{kind}_{uuid.uuid4().hex}"  # unique across concurrent runs on the same server


async def cancel_then_rollback(driver: Any, *, begin: bool) -> CancelAndRollback:
    """Cancel a slow statement of a borrow (the borrow stays open), then call `rollback()` on the
    same connection, then leave the borrow and inspect the backend the statement ran on."""
    marker = _contract_marker("contract")
    async with driver.connection() as connection:
        client = client_of(connection)
        if begin:
            await connection.begin()
        statement = asyncio.create_task(
            connection.fetch_all(f"SELECT pg_sleep({SLEEP}) /* {marker} */", None)
        )
        pid = await _running_statement(marker)
        statement.cancel()
        await asyncio.wait([statement])
        rollback_error = await raised_by(connection.rollback())
    ended = await _backend_gone_after_borrow(driver, pid, expect_gone=begin)
    async with driver.connection() as fresh:
        fresh_pid = await backend_pid(fresh)
        same_client = same_open_client(fresh, client)
    return CancelAndRollback(
        statement.cancelled(), rollback_error, ended, pid, fresh_pid, same_client
    )


@dataclass(frozen=True)
class CancelThenReuse:
    cancelled: bool
    pid_before: int
    pid_after: int
    idle_after: bool
    next_rows: list


async def cancel_then_reuse(driver: Any) -> CancelThenReuse:
    """Cancel a slow autocommit statement, then use the same borrowed connection right away;
    `pid_before` is the backend the cancelled statement ran on."""
    marker = _contract_marker("reuse")
    async with driver.connection() as connection:
        statement = asyncio.create_task(
            connection.fetch_all(f"SELECT pg_sleep({SLEEP}) /* {marker} */", None)
        )
        pid = await _running_statement(marker)
        statement.cancel()
        await asyncio.wait([statement])
        rows = await connection.fetch_all("SELECT 1", None)
        idle = not await in_transaction(connection)
        pid_after = await backend_pid(connection)
    return CancelThenReuse(statement.cancelled(), pid, pid_after, idle, rows)

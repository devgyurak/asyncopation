"""``ASYNCOPATION["kill_on_cancel"]`` on a server. The driver and its killer log in as a user of this run
that owns no other session: an account with global privileges could kill sessions of others by mistake."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from unittest import mock

from asyncopation.drivers.mysql import driver as driver_module
from asyncopation.drivers.mysql.kill import _read_session
from tests.support.e2e_server import _root_connection, grant_on_database_sql
from tests.support.mysql_env import (
    VENDOR,
    admin_query,
    admin_scalar,
    connection_id,
    my_settings,
    open_my_driver,
    poll_server,
    second_session,
    thread_ends,
    waits_for_a_row_lock,
)
from tests.support.run_users import run_user_name, stale_run_users

KILL_USER_PREFIX = "aokill_"
_PASSWORD = "asyncopation"
SOON = 4.0
"""Seconds a KILL may take on a loaded machine; the lock waits below last until the test ends them."""


@asynccontextmanager
async def killing_driver(**pool: Any) -> AsyncGenerator[Any]:
    """An open driver with ``kill_on_cancel``, logged in as a user with rights on the test database only."""
    user = run_user_name(KILL_USER_PREFIX, time.time())
    database = my_settings()["NAME"]
    with contextlib.closing(_root_connection()) as root:
        cursor = root.cursor()
        cursor.execute("SELECT user FROM mysql.user WHERE user LIKE %s", ["aokill\\_%"])
        for stale in stale_run_users([row[0] for row in cursor], KILL_USER_PREFIX, time.time()):
            cursor.execute("DROP USER IF EXISTS %s@'%%'", [stale])
        try:
            cursor.execute("CREATE USER %s@'%%' IDENTIFIED BY %s", [user, _PASSWORD])
            cursor.execute(grant_on_database_sql(database), [user])
            options = {"kill_on_cancel": True, "pool": {"min_size": 1, "max_size": 4, **pool}}
            overrides = {"USER": user, "PASSWORD": _PASSWORD, "ASYNCOPATION": options}
            async with open_my_driver(overrides=overrides) as driver:
                yield driver
        finally:
            cursor.execute("DROP USER IF EXISTS %s@'%%'", [user])


def user_of(driver: Any) -> str:
    return driver._config.conn_kwargs["user"]


async def sessions_of(user: str) -> int:
    schema = "performance_schema" if VENDOR == "mysql" else "information_schema"
    return await admin_scalar(f"SELECT COUNT(*) FROM {schema}.processlist WHERE user = %s", (user,))


@asynccontextmanager
async def locked_row(table: str) -> AsyncGenerator[Any]:
    """The row ``locked`` of ``table`` held by another session until the block ends."""
    await admin_query(f"INSERT INTO {table} (name, qty) VALUES ('locked', 0), ('own', 0)")
    holder = await second_session()
    try:
        await holder.begin()
        async with holder.cursor() as cursor:
            await cursor.execute(f"SELECT * FROM {table} WHERE name = 'locked' FOR UPDATE")
        yield holder
    finally:
        await holder.ensure_closed()


@dataclass(frozen=True)
class CancelledWait:
    cancelled: bool
    ended: bool
    """The session was gone while the lock it waited for was still held."""
    quantities: dict[str, int]
    """The rows once the lock was released."""


async def _cancel_waiting(driver: Any, work: Callable[[Any], Awaitable[Any]]) -> tuple[bool, int]:
    """Cancel ``work(connection)`` once its session waits for a row lock."""
    held: list[int] = []

    async def worker() -> None:
        async with driver.connection() as connection:
            held.append(await connection_id(connection))
            await work(connection)

    async def waiting() -> bool:
        return task.done() or (bool(held) and await waits_for_a_row_lock(held[0]))

    task = asyncio.create_task(worker())
    try:
        await poll_server(waiting, within=10)
    finally:
        task.cancel()
        await asyncio.wait([task])
    return task.cancelled(), held[0]


def _update(table: str, name: str) -> str:
    return f"UPDATE {table} SET qty = qty + 1 WHERE name = '{name}'"


async def cancel_a_write_waiting_for_a_lock(
    driver: Any, table: str, *, transactional: bool
) -> CancelledWait:
    """An UPDATE waits for another session's row lock and is cancelled, in autocommit or after a first
    UPDATE in a transaction."""

    async def write(connection: Any) -> None:
        if transactional:
            await connection.begin()
            await connection.execute(_update(table, "own"), None)
        await connection.execute(_update(table, "locked"), None)

    async with locked_row(table):
        cancelled, thread = await _cancel_waiting(driver, write)
        ended = await thread_ends(thread, within=SOON)
    await thread_ends(thread, within=10)
    rows = await admin_query(f"SELECT name, qty FROM {table}")
    return CancelledWait(cancelled, ended, dict(rows))


@dataclass(frozen=True)
class Burst:
    ended: list[bool]
    killers: int
    """Sessions of the user beyond the pool's own once all KILLs were sent."""


async def cancel_a_burst(driver: Any, table: str, *, size: int = 4) -> Burst:
    """``size`` tasks wait for one lock and are cancelled together."""

    async def write(connection: Any) -> None:
        await connection.execute(_update(table, "locked"), None)

    async with locked_row(table):
        stopped = await asyncio.gather(*(_cancel_waiting(driver, write) for _ in range(size)))
        ended = [await thread_ends(thread, within=SOON) for _, thread in stopped]
        stats = driver.pool_stats()
        killers = await sessions_of(user_of(driver)) - stats.in_use - stats.idle
    return Burst(ended, killers)


async def cancel_after_the_killer_was_killed(driver: Any, table: str) -> tuple[bool, bool]:
    """A first cancel opens the killer's connection, an administrator ends it, a second cancel follows:
    whether each session ended."""

    async def write(connection: Any) -> None:
        await connection.execute(_update(table, "locked"), None)

    async with locked_row(table):
        _, first = await _cancel_waiting(driver, write)
        first_ended = await thread_ends(first, within=SOON)
        killer = driver._killer._own.id
        await admin_query(f"KILL CONNECTION {killer}")
        await thread_ends(killer)
        _, second = await _cancel_waiting(driver, write)
        return first_ended, await thread_ends(second, within=SOON)


async def close_while_a_write_waits(table: str) -> tuple[bool, bool]:
    """The driver is closed while an UPDATE it did not cancel waits for a row lock: whether it was
    still waiting then, and whether its session ended while the lock was still held."""
    held: list[int] = []

    async def worker(driver: Any) -> None:
        async with driver.connection() as connection:
            held.append(await connection_id(connection))
            await connection.execute(_update(table, "locked"), None)

    async def waiting() -> bool:
        return task.done() or (bool(held) and await waits_for_a_row_lock(held[0]))

    async with locked_row(table), killing_driver() as driver:
        task = asyncio.create_task(worker(driver))
        await poll_server(waiting, within=10)
        still_waiting = not task.done()
        with mock.patch.object(driver_module, "_CLOSE_TIMEOUT", 1.0):
            await driver.close()
        await asyncio.wait([task])
        return still_waiting, await thread_ends(held[0], within=SOON)


async def session_after_a_statement(driver: Any) -> tuple[int, int]:
    """The sessions of two borrows one after the other, on a pool of one, each with a statement that
    finishes; every queued KILL is done before the second."""
    seen: list[int] = []
    for _ in range(2):
        async with driver.connection() as connection:
            await connection.execute("SELECT 1", None)
            seen.append(await connection_id(connection))
        await settle(driver)
    return seen[0], seen[1]


async def server_starts(driver: Any) -> tuple[int, set[tuple[str, int]]]:
    """How many sessions read the server's identity, and what they read, over more than a second and in
    several time zones."""
    sessions, seen = set(), set()
    async with driver.connection() as one, driver.connection() as another:
        for zone in ("+00:00", "+05:30", "SYSTEM") * 2:
            for connection in (one, another):
                await connection.execute(f"SET time_zone = '{zone}'", None)
                session = await _read_session(connection._raw, driver._killer._session_sql)
                sessions.add(session.id)
                seen.add((session.server, session.started))
            await asyncio.sleep(0.3)
    return len(sessions), seen


async def drop_a_stream(driver: Any) -> tuple[BaseException | None, int]:
    """An error in the body of an unbuffered stream drops the connection: the error, the session."""
    held = 0
    try:
        async with driver.connection() as connection:
            held = await connection_id(connection)
            sql = (
                "SELECT a.id FROM information_schema.collations a, information_schema.collations b"
            )
            async with connection.stream(sql, None, 10) as chunks:
                await anext(chunks)
                raise ValueError("body failed")
    except ValueError as error:
        return error, held
    return None, held


async def settle(driver: Any) -> None:
    async with asyncio.timeout(10):
        await driver._killer._queue.join()


async def sessions_left_by_a_closed_driver(table: str) -> tuple[bool, int]:
    """The driver is closed right after a cancel, while the lock is still held: whether the cancelled
    session ended, and the sessions its user has left."""

    async def write(connection: Any) -> None:
        await connection.execute(_update(table, "locked"), None)

    async with locked_row(table), killing_driver() as driver:
        _, thread = await _cancel_waiting(driver, write)
        await driver.close()
        ended = await thread_ends(thread, within=SOON)
        user = user_of(driver)

        async def gone() -> bool:
            return await sessions_of(user) == 0

        with contextlib.suppress(TimeoutError):
            await poll_server(gone, within=SOON)
        return ended, await sessions_of(user)

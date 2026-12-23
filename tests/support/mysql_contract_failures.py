"""MySQL/MariaDB twins of PostgreSQL driver-contract scenarios: cancellation at COMMIT, of a write
inside ``begin()``, during a stream's drain (bounded by 5 s in autocommit), after the connection's
own thread was killed and inside a raw ``BEGIN``; errors after a ``KILL`` (also inside ``begin()``
and in streams); a savepoint after an integrity error; a server error midway through a stream; a
release racing a cancelled waiter; ``open()`` and a first borrow with a temporary login that stops
working.

asyncmy closes the socket of a cancelled statement and sends no ``KILL`` (ADR-0003 Decision 7), so
the server may still finish a cancelled ``COMMIT``: no scenario here reports whether such a row
was kept. Each scenario drives the driver and returns a frozen description of the aftermath; the
tests assert.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import time
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from asyncopation.drivers.base import PoolStats
from tests.support.aio import collect, wait_until, wait_while_running
from tests.support.live_backend import IN_TRANSACTION_SQL
from tests.support.mysql_env import (
    SLEEP_SECONDS,
    Row,
    admin_query,
    admin_script,
    build_my_driver,
    connection_id,
    insert_named,
    kill_thread,
    live_threads_settle_to,
    open_my_driver,
    poll_server,
    server_thread,
    settled_stats,
    statement_running,
    thread_ends,
    timed,
    tracked_pool_threads,
)
from tests.support.mysql_scenarios import LATE_ERROR_SQL, SLOW_SERIES_SQL, error_of
from tests.support.run_users import run_user_name, stale_run_users

AUTOCOMMIT_SQL = "SELECT @@autocommit"


def _marker() -> str:
    return f"asyncopation_{uuid.uuid4().hex[:12]}"


def asyncmy_error(name: str) -> type[BaseException]:
    """An exception class of ``asyncmy.errors`` (imported lazily: PostgreSQL runs lack asyncmy)."""
    import asyncmy.errors

    return getattr(asyncmy.errors, name)


async def _next_borrow(driver: Any) -> tuple[int, list[Row], int]:
    """(connection id, ``SELECT 1`` rows, ``@@autocommit``) of the next borrower."""
    async with driver.connection() as conn:
        next_id = await connection_id(conn)
        rows = await conn.fetch_all("SELECT 1", None)
        autocommit = (await conn.fetch_all(AUTOCOMMIT_SQL, None))[0][0]
    return next_id, rows, autocommit


async def _finish(task: asyncio.Task[Any]) -> None:
    """Wait for ``task``; a missed cancellation point must not hang the test (bounded)."""
    await asyncio.wait([task], timeout=15.0)
    if not task.done():
        task.cancel()
        await asyncio.wait([task])


# --------------------------------------------------------------------------- cancellation
@dataclass(frozen=True)
class GatedCancel:
    reached: bool  # the gate fired: the cancellation hit the intended call
    cancelled: bool
    error: BaseException | None  # what the task raised instead of being cancelled
    held_id: int
    held_thread_ended: bool  # the server session of the cancelled connection is gone
    next_id: int
    next_rows: list[Row]
    next_autocommit: int
    final: PoolStats


async def _gated_cancel(driver: Any, worker: Any, gate_name: str) -> GatedCancel:
    from tests.support.transaction.live_cancel import GATES, gated

    held: dict[str, int] = {}
    gates = {
        "commit": GATES["commit"],
        "close-cursor": lambda: gated(_mysql_connection(), "_close_cursor", _any_call, hold=False),
    }
    with gates[gate_name]() as gate:
        task = asyncio.create_task(worker(held))
        await _finish(task)
    error = None if task.cancelled() else task.exception()
    ended = await thread_ends(held["thread"], within=10.0)
    next_id, rows, autocommit = await _next_borrow(driver)
    final = await settled_stats(driver, min_idle=1)
    return GatedCancel(
        gate.reached.is_set(),
        task.cancelled(),
        error,
        held["id"],
        ended,
        next_id,
        rows,
        autocommit,
        final,
    )


def _mysql_connection() -> Any:
    from asyncopation.drivers.mysql.connection import MySQLConnection

    return MySQLConnection


def _any_call(*args: Any, **kwargs: Any) -> bool:
    return True


async def cancel_during_commit(driver: Any, table: str) -> GatedCancel:
    """``begin()``, an insert, then a cancel delivered while the driver's ``COMMIT`` is on the
    wire (the ``commit`` gate of ``live_cancel``). Whether the server kept the row is not
    reported: asyncmy sends no ``KILL``, so the server may finish the ``COMMIT``."""

    async def worker(held: dict[str, int]) -> None:
        async with driver.connection() as conn:
            held["id"] = await connection_id(conn)
            await conn.begin()
            held["thread"] = await server_thread(conn)
            await insert_named(conn, table, "a")
            await conn.commit()

    return await _gated_cancel(driver, worker, "commit")


async def cancel_during_stream_drain(driver: Any) -> GatedCancel:
    """Leave a stream of slow rows after its first chunk (autocommit); the cancellation arrives
    at the first suspension of the cursor close, which drains the unread rows (bounded by 5 s in
    autocommit)."""
    # The stream itself says which thread runs it: behind a proxy another statement may use another.
    sql = SLOW_SERIES_SQL.replace("SELECT n", "SELECT CONNECTION_ID() + 0", 1)

    async def worker(held: dict[str, int]) -> None:
        async with driver.connection() as conn:
            held["id"] = await connection_id(conn)
            async with conn.stream(sql, None, 1) as chunks:
                held["thread"] = (await anext(chunks))[0][0]

    return await _gated_cancel(driver, worker, "close-cursor")


@dataclass(frozen=True)
class KilledThenCancelled:
    killed: bool  # the connection's own server thread was gone before the cancel
    cancelled: bool
    error: BaseException | None
    after: PoolStats  # once nothing is in use or waiting
    next_rows: list[Row]
    final: PoolStats


async def cancel_after_own_thread_killed(driver: Any) -> KilledThenCancelled:
    """``begin()``, then the connection's own server thread is killed from the admin connection,
    then the body is cancelled: the cleanup on release (a ``ROLLBACK`` on a dead socket) fails,
    and the cancellation must still propagate."""
    ready = asyncio.Event()
    killed: dict[str, bool] = {}

    async def worker() -> None:
        async with driver.connection() as conn:
            await conn.begin()
            killed["ok"] = await kill_thread(await server_thread(conn))
            ready.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(worker())
    waiter = asyncio.create_task(ready.wait())
    await asyncio.wait({task, waiter}, timeout=15.0, return_when=asyncio.FIRST_COMPLETED)
    waiter.cancel()
    task.cancel()
    await asyncio.wait([task])
    error = None if task.cancelled() else task.exception()
    after = await settled_stats(driver)
    _, rows, _ = await _next_borrow(driver)
    final = await settled_stats(driver, min_idle=1)
    return KilledThenCancelled(killed.get("ok", False), task.cancelled(), error, after, rows, final)


@dataclass(frozen=True)
class RawBeginCancel:
    cancelled: bool
    seen_uncommitted: int  # the row was visible to a READ UNCOMMITTED reader before the cancel
    held_id: int
    held_thread_ended: bool
    rows_left: int  # READ UNCOMMITTED count once the server rolled the transaction back
    next_id: int
    next_autocommit: int
    next_in_transaction: int  # the next borrower is inside a transaction (read on the server)


async def dirty_count(table: str, name: str) -> int:
    """Rows named ``name`` as a READ UNCOMMITTED reader sees them (uncommitted ones included)."""
    rows = await admin_script(
        [
            "SET SESSION TRANSACTION ISOLATION LEVEL READ UNCOMMITTED",
            f"SELECT COUNT(*) FROM {table} WHERE name = %s",
        ],
        (name,),
    )
    return int(rows[0][0])


async def dirty_count_settled(table: str, name: str, within: float = 5.0) -> int:
    """`dirty_count` once it reached 0 (the session can leave the processlist before InnoDB has
    finished rolling its transaction back), or its last value after `within` seconds."""

    async def gone() -> bool:
        return await dirty_count(table, name) == 0

    with contextlib.suppress(TimeoutError):
        await poll_server(gone, within=within)
    return await dirty_count(table, name)


async def cancel_in_raw_begin(driver: Any, table: str) -> RawBeginCancel:
    """``BEGIN`` as plain SQL (the driver does not know about it), an insert, then a cancel while
    a later statement sleeps. The server rolls the transaction back once the cancelled statement
    ends and it reads the closed connection (no ``KILL``: ``SLEEP`` notices within about 5 s)."""
    marker = _marker()
    held: dict[str, int] = {}

    async def worker() -> None:
        async with driver.connection() as conn:
            held["id"] = await connection_id(conn)
            await conn.execute("BEGIN", None)
            held["thread"] = await server_thread(conn)
            await insert_named(conn, table, "a")
            await conn.fetch_all(f"SELECT SLEEP({SLEEP_SECONDS}) /* {marker} */", None)

    task = asyncio.create_task(worker())
    try:
        running = functools.partial(statement_running, marker)
        await wait_while_running(task, running, within=10.0, poll=poll_server)
        seen = await dirty_count(table, "a")
    finally:  # a failed wait must not leave the worker holding its row in SLEEP(30)
        task.cancel()
        await asyncio.wait([task])
    ended = await thread_ends(held["thread"], within=15.0)
    left = await dirty_count_settled(table, "a")
    async with driver.connection() as conn:
        next_id = await connection_id(conn)
        autocommit = (await conn.fetch_all(AUTOCOMMIT_SQL, None))[0][0]
        inside = int((await conn.fetch_all(IN_TRANSACTION_SQL, None))[0][0])
    return RawBeginCancel(
        task.cancelled(), seen, held["id"], ended, left, next_id, autocommit, inside
    )


@dataclass(frozen=True)
class CancelledWriteInBegin:
    cancelled: bool
    held_id: int
    held_thread_ended: bool
    qty_after: int  # the row's committed value once the server ended the cancelled session


WRITE_SLEEP = 2  # the cancelled UPDATE's own SLEEP: the server finishes it, then rolls back


async def cancel_a_write_in_begin(driver: Any, table: str) -> CancelledWriteInBegin:
    """A row with ``qty = 0`` is committed; then, inside the driver's ``begin()``, an ``UPDATE``
    that sets it to 1 and sleeps is cancelled while it runs. asyncmy closes the socket and sends no
    ``KILL``: the server finishes the ``UPDATE`` and rolls the open transaction back when it sees
    the closed connection."""
    marker = _marker()
    held: dict[str, int] = {}
    await admin_query(f"INSERT INTO {table} (name, qty) VALUES ('w', 0)")

    async def worker() -> None:
        async with driver.connection() as conn:
            held["id"] = await connection_id(conn)
            await conn.begin()
            held["thread"] = await server_thread(conn)
            await conn.execute(
                f"UPDATE {table} SET qty = 1 + SLEEP({WRITE_SLEEP}) * 0 "
                f"WHERE name = 'w' /* {marker} */",
                None,
            )

    task = asyncio.create_task(worker())
    try:
        running = functools.partial(statement_running, marker)
        await wait_while_running(task, running, within=10.0, poll=poll_server)
    finally:
        task.cancel()
        await asyncio.wait([task])
    ended = await thread_ends(held["thread"], within=15.0)
    rows = await admin_query(f"SELECT qty FROM {table} WHERE name = 'w'")
    return CancelledWriteInBegin(task.cancelled(), held["id"], ended, int(rows[0][0]))


# --------------------------------------------------------------------------- dead connections
@dataclass(frozen=True)
class KillOutcome:
    error: BaseException | None
    killed: bool
    killed_id: int
    next_id: int
    next_rows: list[Row]
    final: PoolStats


async def kill_in_transaction_then_query(driver: Any) -> KillOutcome:
    """``begin()`` and a statement, the connection's server thread killed, then one more
    statement on it; borrow again afterwards."""
    async with driver.connection() as conn:
        await conn.begin()
        await conn.fetch_all("SELECT 1", None)
        killed_id = await connection_id(conn)
        killed = await kill_thread(await server_thread(conn))
        error = await error_of(conn.fetch_all("SELECT 1", None))
    await settled_stats(driver)
    next_id, rows, _ = await _next_borrow(driver)
    final = await settled_stats(driver, min_idle=1)
    return KillOutcome(error, killed, killed_id, next_id, rows, final)


@dataclass(frozen=True)
class StreamAfterKill:
    killed: bool
    error: BaseException | None


async def _first_chunk(conn: Any) -> list[Row]:
    async with conn.stream("SELECT 1", None, 10) as chunks:
        return await anext(chunks)


async def stream_after_kill(driver: Any) -> StreamAfterKill:
    """The exception a stream raises as the first use of a connection whose thread was killed."""
    async with driver.connection() as conn:
        killed = await kill_thread(await server_thread(conn))
        error = await error_of(_first_chunk(conn))
    return StreamAfterKill(killed, error)


# --------------------------------------------------------------------------- transactions
async def savepoint_after_integrity_error(conn: Any, table: str) -> BaseException | None:
    """Duplicate insert under a savepoint, roll back to it, keep working, commit."""
    await conn.begin()
    await insert_named(conn, table, "a")
    await conn.savepoint("sp_1")
    error = await error_of(insert_named(conn, table, "a"))
    await conn.rollback_to_savepoint("sp_1")
    await insert_named(conn, table, "b")
    await conn.commit()
    return error


@dataclass(frozen=True)
class StreamErrorRecovery:
    error: BaseException | None
    rollback_error: BaseException | None
    rows_after: list[Row] | None  # `SELECT 1` on the same connection after the rollback
    reuse_error: BaseException | None
    next_autocommit: int
    next_rows: list[Row]


async def _consume(conn: Any, sql: str) -> None:
    async with conn.stream(sql, None, 1) as chunks:
        await collect(chunks)


async def _rows_or_error(conn: Any) -> tuple[list[Row] | None, BaseException | None]:
    try:
        return await conn.fetch_all("SELECT 1", None), None
    except Exception as exc:
        return None, exc


async def stream_error_then_rollback(driver: Any, *, transactional: bool) -> StreamErrorRecovery:
    """A stream (chunk 1) whose third row makes the server fail, then ``rollback()`` and
    ``SELECT 1`` on the same connection; then what the next borrower sees."""
    async with driver.connection() as conn:
        if transactional:
            await conn.begin()
        error = await error_of(_consume(conn, LATE_ERROR_SQL))
        rollback_error = await error_of(conn.rollback())
        rows, reuse_error = await _rows_or_error(conn)
    _, next_rows, autocommit = await _next_borrow(driver)
    return StreamErrorRecovery(error, rollback_error, rows, reuse_error, autocommit, next_rows)


# --------------------------------------------------------------------------- pool
@dataclass(frozen=True)
class SameTickOutcome:
    cancelled: bool
    holder_id: int
    next_id: int
    after: PoolStats


async def release_and_cancel_waiter_together(driver: Any) -> SameTickOutcome:
    """ADR-0001 6a: the holder releases in the same loop tick in which the waiter is cancelled."""

    async def waiter() -> None:
        async with driver.connection():
            return

    async def queued() -> bool:
        return driver.pool_stats().waiting == 1

    async with driver.connection() as holder:
        holder_id = await connection_id(holder)
        task = asyncio.create_task(waiter())
        try:
            await wait_until(queued)
        except BaseException:  # the wait failed: the waiter must not outlive the scenario
            task.cancel()
            await asyncio.wait([task])
            raise
        task.cancel()  # in the same tick as the release
    await asyncio.wait([task])
    after = await settled_stats(driver, min_idle=1)
    async with driver.connection() as conn:
        next_id = await connection_id(conn)
    return SameTickOutcome(task.cancelled(), holder_id, next_id, after)


@dataclass(frozen=True)
class CancelAfterCheckout:
    cancelled: bool
    after: PoolStats


async def cancel_right_after_the_pool_hands_out_a_connection(
    *, health_checks: bool
) -> CancelAfterCheckout:
    """ADR-0001 Decision 8: the borrower's task is cancelled at the moment asyncmy's pool hands it a
    connection. The cancel must land where the borrow owns the connection (so it is released),
    never between the checkout and the borrow taking it over. With `CONN_HEALTH_CHECKS` the
    cancel lands in the ping instead, which drops the connection."""
    async with open_my_driver(
        pool={"min_size": 1, "max_size": 1, "timeout": 10},
        overrides={"CONN_HEALTH_CHECKS": health_checks},
    ) as driver:
        # The ping drops the connection it was cancelled in: nothing stays idle then.
        return await _cancel_at_checkout(driver, idle=0 if health_checks else 1)


async def _cancel_at_checkout(driver: Any, *, idle: int) -> CancelAfterCheckout:
    pool = driver._pool
    real_acquire = pool.acquire

    async def acquire_then_cancel() -> Any:
        raw = await real_acquire()
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        return raw

    async def borrower() -> None:
        async with driver.connection():
            await asyncio.sleep(0)

    pool.acquire = acquire_then_cancel
    try:
        task = asyncio.create_task(borrower())
        await asyncio.wait([task])
    finally:
        pool.acquire = real_acquire
    after = await settled_stats(driver, min_idle=idle)
    return CancelAfterCheckout(task.cancelled(), after)


@asynccontextmanager
async def _gated_pool_connect() -> AsyncGenerator[tuple[asyncio.Event, asyncio.Event]]:
    """asyncmy's pool opens new connections through a connect that waits for `release` after
    setting `entered`."""
    import asyncmy.pool

    pool_module: Any = asyncmy.pool
    real = pool_module.connect
    entered, release = asyncio.Event(), asyncio.Event()

    async def gated(**kwargs: Any) -> Any:
        entered.set()
        await release.wait()
        return await real(**kwargs)

    pool_module.connect = gated
    try:
        yield entered, release
    finally:
        pool_module.connect = real
        release.set()


async def pool_stats_while_a_connection_opens() -> PoolStats:
    """ADR-0004 Decision 6: a ``min_size=0`` pool, a borrow that has to open a connection, and the
    pool counters read while that connection is still being opened."""
    driver = build_my_driver(pool={"min_size": 0, "max_size": 2, "timeout": 5})
    await driver.open()
    try:
        async with _gated_pool_connect() as (entered, release):
            task = asyncio.create_task(_borrow(driver))
            try:
                await asyncio.wait_for(entered.wait(), timeout=5)
                stats = driver.pool_stats()
                release.set()
                await task
            finally:  # a failed wait must not leave the borrow behind the closed driver
                task.cancel()
                await asyncio.wait([task])
    finally:
        await driver.close()
    return stats


# --------------------------------------------------------------------------- temporary login
@dataclass(frozen=True)
class Login:
    user: str
    password: str


TMP_LOGIN_PREFIX = "aotmp_"  # MySQL user names are at most 32 characters


def new_login_name(now: float) -> str:
    """`aotmp_<epoch seconds>_<hex>` (see `tests.support.run_users`)."""
    return run_user_name(TMP_LOGIN_PREFIX, now)


def stale_logins(users: list[str], now: float) -> list[str]:
    """The `aotmp_<epoch>_<hex>` users a killed run left behind (see `tests.support.run_users`)."""
    return stale_run_users(users, TMP_LOGIN_PREFIX, now)


async def _drop_stale_logins() -> None:
    rows = await admin_query("SELECT user FROM mysql.user WHERE user LIKE %s", ("aotmp\\_%",))
    for user in stale_logins([row[0] for row in rows], time.time()):
        await admin_query(f"DROP USER IF EXISTS '{user}'@'%'")


@asynccontextmanager
async def temporary_login(password: str) -> AsyncGenerator[Login]:
    """A user of this run (no grants: it logs in to ``information_schema``); dropped afterwards.

    The test account has ``CREATE USER`` but no ``GRANT OPTION``, so the user gets no privilege
    on the test database; a session needs none to log in to ``information_schema``.
    """
    await _drop_stale_logins()
    user = new_login_name(time.time())
    await admin_query(f"CREATE USER '{user}'@'%%' IDENTIFIED BY %s", (password,))
    try:
        yield Login(user, password)
    finally:
        await admin_query(f"DROP USER IF EXISTS '{user}'@'%'")


def login_overrides(login: Login, password: str) -> dict[str, Any]:
    return {"USER": login.user, "PASSWORD": password, "NAME": "information_schema"}


async def set_password(login: Login, password: str) -> None:
    await admin_query(f"ALTER USER '{login.user}'@'%%' IDENTIFIED BY %s", (password,))


async def set_locked(login: Login, *, locked: bool) -> None:
    action = "LOCK" if locked else "UNLOCK"
    await admin_query(f"ALTER USER '{login.user}'@'%' ACCOUNT {action}")


async def user_exists(user: str) -> bool:
    return bool(await admin_query("SELECT 1 FROM mysql.user WHERE user = %s", (user,)))


@dataclass(frozen=True)
class ReopenOutcome:
    first_error: BaseException | None
    retry_error: BaseException | None
    stats_after_retry: PoolStats
    user_rows: list[Row]  # `CURRENT_USER()` of a borrowed connection after the retry
    user_dropped: bool


async def reopen_after_password_change() -> ReopenOutcome:
    """Fail ``open()`` with a stale password, then retry on the same driver once it is valid."""
    async with temporary_login("pw1") as login:
        driver = build_my_driver(
            overrides=login_overrides(login, "pw1"), pool={"min_size": 1, "timeout": 2}
        )
        await set_password(login, "pw2")
        failed = await timed(driver.open(), limit=8)
        await set_password(login, "pw1")
        try:
            retried = await timed(driver.open(), limit=8)
            stats = await settled_stats(driver, min_idle=1)
            async with driver.connection() as conn:
                user_rows = await conn.fetch_all(
                    "SELECT SUBSTRING_INDEX(CURRENT_USER(), '@', 1)", None
                )
        finally:
            await driver.close()
    return ReopenOutcome(
        failed.error, retried.error, stats, user_rows, not await user_exists(login.user)
    )


@dataclass(frozen=True)
class FailedBorrow:
    error: BaseException | None
    elapsed: float
    acquire_timeout: float
    close_error: BaseException | None
    close_elapsed: float
    stats_after_close: PoolStats
    threads_opened: int  # pooled connections the pool opened (before the account was locked)
    live_threads_after_close: int


ACQUIRE_TIMEOUT = 3.0


async def borrow_after_account_locked() -> FailedBorrow:
    """A ``min_size=0`` pool: one borrow connects and holds its connection, the account is
    locked (``ALTER USER ... ACCOUNT LOCK``), and a second borrow, which needs a new connection,
    cannot log in. Then the first connection is returned and the driver closed."""
    async with temporary_login("pw1") as login:
        pool = {"min_size": 0, "max_size": 2, "timeout": ACQUIRE_TIMEOUT}
        with tracked_pool_threads() as threads:
            driver = build_my_driver(overrides=login_overrides(login, "pw1"), pool=pool)
            try:
                await driver.open()
                async with driver.connection() as holder:
                    await holder.fetch_all("SELECT 1", None)
                    await set_locked(login, locked=True)
                    result = await timed(_borrow(driver), limit=ACQUIRE_TIMEOUT + 5)
            finally:
                closed = await timed(driver.close(), limit=15)
            stats = driver.pool_stats()
            live = await live_threads_settle_to(threads, 0)
    return FailedBorrow(
        result.error,
        result.elapsed,
        ACQUIRE_TIMEOUT,
        closed.error,
        closed.elapsed,
        stats,
        len(threads),
        live,
    )


async def _borrow(driver: Any) -> None:
    async with driver.connection() as conn:
        await conn.fetch_all("SELECT 1", None)

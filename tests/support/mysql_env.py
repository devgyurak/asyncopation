"""Vocabulary, settings, driver factories and the admin connection for MySQL/MariaDB driver tests.

The asyncmy driver is imported lazily so that modules which only need the vocabulary import
without it. The admin connection is a plain asyncmy autocommit connection of the test user.
"""

from __future__ import annotations

import copy
import re
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Sequence
from contextlib import asynccontextmanager, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from unittest import mock

import pytest
from django.db import connections

from asyncopation.drivers.base import PoolStats
from harness.settings import DIRECT_PORT, PROXY, VENDOR
from tests.support.aio import wait_until

MYSQL_FAMILY = pytest.mark.skipif(
    VENDOR not in ("mysql", "mariadb"), reason="MySQL/MariaDB driver tests"
)
MARIADB_ONLY = pytest.mark.skipif(VENDOR != "mariadb", reason="MariaDB only")
MYSQL_ONLY = pytest.mark.skipif(VENDOR != "mysql", reason="MySQL only")

RUN_ID = uuid.uuid4().hex[:8]  # global DB object names carry it: concurrent checkouts share a DB
SCRATCH_TABLE = f"asyncopation_scratch_{RUN_ID}"
# Check constraint names are unique per schema in MySQL: the name carries the run id too.
SCRATCH_DDL = (
    "id INT AUTO_INCREMENT PRIMARY KEY, name VARCHAR(64) NOT NULL UNIQUE, "
    f"qty INT NOT NULL DEFAULT 0, CONSTRAINT qty_not_negative_{RUN_ID} CHECK (qty >= 0)"
)
SLEEP_SECONDS = 30

type Row = tuple[Any, ...]


# --------------------------------------------------------------------------- settings, drivers
def my_settings(
    *,
    options: dict[str, Any] | None = None,
    pool: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A Django DATABASES entry for the test database, with OPTIONS merged.

    Pool options live under the top-level ``ASYNCOPATION`` key (ADR-0001 Decision 8), never in
    ``OPTIONS``: Django forwards every ``OPTIONS`` key to ``MySQLdb.connect``.
    """
    settings_dict = copy.deepcopy(dict(connections["default"].settings_dict))
    settings_dict["OPTIONS"] = {**settings_dict.get("OPTIONS", {}), **(options or {})}
    if pool is not None:
        settings_dict["ASYNCOPATION"] = {"pool": pool}
    settings_dict.update(overrides or {})
    return settings_dict


def build_my_driver(
    *,
    options: dict[str, Any] | None = None,
    pool: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
) -> Any:
    """A `MySQLDriver` that is not opened yet."""
    from asyncopation.drivers.mysql import MySQLDriver

    settings_dict = my_settings(options=options, pool=pool, overrides=overrides)
    return MySQLDriver.from_settings("default", settings_dict, use_tz=True, time_zone="UTC")


@asynccontextmanager
async def open_my_driver(
    *,
    options: dict[str, Any] | None = None,
    pool: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
) -> AsyncGenerator[Any]:
    driver = build_my_driver(options=options, pool=pool, overrides=overrides)
    await driver.open()
    try:
        yield driver
    finally:
        await driver.close()


# --------------------------------------------------------------------------- admin connection
# The admin connection of the polling loop running in this task (`admin_session`), if any.
_POLLING_ADMIN: ContextVar[Any | None] = ContextVar("mysql_polling_admin", default=None)


def direct_port() -> int:
    """The database server's own port, also while the alias goes through a proxy (issue #89): only the
    server knows its sessions, and a proxy answers some statements itself."""
    return int(connections["default"].settings_dict["PORT"]) if PROXY is None else DIRECT_PORT


async def _admin_connect() -> Any:
    import asyncmy

    cfg = connections["default"].settings_dict
    conn = await asyncmy.connect(
        host=cfg["HOST"],
        port=direct_port(),
        user=cfg["USER"],
        password=cfg["PASSWORD"],
        database=cfg["NAME"],
        charset="utf8mb4",
        autocommit=True,
    )
    try:
        async with conn.cursor() as cursor:
            # A lock a regressed driver left behind must turn into a red test, not into a DROP
            # that waits for a year (the server default of `lock_wait_timeout`).
            await cursor.execute("SET SESSION lock_wait_timeout = 5")
    except BaseException:
        await conn.ensure_closed()
        raise
    return conn


async def second_session() -> Any:
    """A connection of its own (autocommit) for a second session that holds locks across
    statements; the caller closes it (`ensure_closed()`)."""
    return await _admin_connect()


@asynccontextmanager
async def admin_session() -> AsyncGenerator[None]:
    """Every admin statement of this task runs on ONE connection while active.

    A polling loop asks the server every 50 ms; a new TCP connection per poll leaves thousands of
    sockets in TIME_WAIT and runs out of local ports (`OSError: [Errno 49]` on macOS). A nested
    session gets a connection of its own: a timeout of the inner wait cancels the query it is in,
    and asyncmy closes a connection whose query was cancelled. Only for sequential polling: tasks
    started inside inherit the connection.
    """
    conn = await _admin_connect()
    token = _POLLING_ADMIN.set(conn)
    try:
        yield
    finally:
        _POLLING_ADMIN.reset(token)
        await conn.ensure_closed()


async def poll_server(predicate: Callable[[], Awaitable[bool]], *, within: float = 5.0) -> None:
    """`wait_until` for a predicate that reads the server through the admin helpers: one admin
    connection for the whole wait (see `admin_session`)."""
    async with admin_session():
        await wait_until(predicate, within=within)


async def _run(conn: Any, statements: Sequence[str], params: Sequence[Any] | None) -> list[Row]:
    async with conn.cursor() as cursor:
        for statement in statements[:-1]:
            await cursor.execute(statement)
        await cursor.execute(statements[-1], params)
        return [tuple(row) for row in await cursor.fetchall()]


async def admin_script(statements: Sequence[str], params: Sequence[Any] | None = None) -> list[Row]:
    """Run statements in order on ONE separate autocommit connection; rows of the last one.

    `params` go to the last statement only. A statement without a result set yields `[]`. Inside
    `admin_session` the session's connection is used; otherwise a new one, closed afterwards.
    """
    polling = _POLLING_ADMIN.get()
    if polling is not None:
        return await _run(polling, statements, params)
    conn = await _admin_connect()
    try:
        return await _run(conn, statements, params)
    finally:
        await conn.ensure_closed()


async def admin_query(sql: str, params: Sequence[Any] | None = None) -> list[Row]:
    return await admin_script([sql], params)


async def admin_scalar(sql: str, params: Sequence[Any] | None = None) -> Any:
    return (await admin_query(sql, params))[0][0]


async def create_scratch_table() -> str:
    await admin_query(f"DROP TABLE IF EXISTS {SCRATCH_TABLE}")
    await admin_query(f"CREATE TABLE {SCRATCH_TABLE} ({SCRATCH_DDL}) ENGINE=InnoDB")
    return SCRATCH_TABLE


async def drop_scratch_table() -> None:
    await admin_query(f"DROP TABLE IF EXISTS {SCRATCH_TABLE}")


async def scratch_count(table: str = SCRATCH_TABLE) -> int:
    return await admin_scalar(f"SELECT COUNT(*) FROM {table}")


async def scratch_names(table: str = SCRATCH_TABLE) -> list[str]:
    return [row[0] for row in await admin_query(f"SELECT name FROM {table} ORDER BY id")]


async def scratch_rows(conn: Any, table: str = SCRATCH_TABLE) -> list[Row]:
    return await conn.fetch_all(f"SELECT name, qty FROM {table} ORDER BY id", None)


async def insert_named(conn: Any, table: str, name: str, qty: int = 0) -> None:
    await conn.execute(f"INSERT INTO {table} (name, qty) VALUES (%s, %s)", (name, qty))


# --------------------------------------------------------------------------- server facts
async def server_scalar(sql: str) -> Any:
    """First column of the first row of `sql`, from the admin connection."""
    return await admin_scalar(sql)


@contextmanager
def tracked_pool_threads() -> Generator[list[int]]:
    """Server thread ids of every connection the pool opens while active.

    Counting by id keeps leak checks per run: other connections on the shared server (other
    tests, other checkouts) are never part of the count. The driver's probe and the admin
    connections are not counted.
    """
    import asyncmy.pool

    from asyncopation.drivers.mysql import driver as driver_module

    pool_module: Any = asyncmy.pool
    real = pool_module.connect
    real_member = driver_module._connect_pool_member
    seen: list[int] = []

    async def recording(**kwargs: Any) -> Any:
        conn = await real(**kwargs)
        seen.append(conn.thread_id())
        return conn

    async def record_member(*args: Any, **kwargs: Any) -> Any:
        conn = await real_member(*args, **kwargs)
        seen.append(conn.thread_id())
        return conn

    with (
        mock.patch.object(pool_module, "connect", recording),
        mock.patch.object(driver_module, "_connect_pool_member", record_member),
    ):
        yield seen


async def live_thread_count(thread_ids: Sequence[int]) -> int:
    """How many of `thread_ids` still exist on the server."""
    if not thread_ids:
        return 0
    listed = ", ".join(str(int(i)) for i in thread_ids)
    table = "performance_schema" if VENDOR == "mysql" else "information_schema"
    return await admin_scalar(f"SELECT COUNT(*) FROM {table}.processlist WHERE id IN ({listed})")


async def live_threads_settle_to(
    thread_ids: Sequence[int], expected: int, *, within: float = 10.0
) -> int:
    """`live_thread_count` once it equals `expected` (the last value when that never happens)."""

    async def settled() -> bool:
        return await live_thread_count(thread_ids) == expected

    with suppress(TimeoutError):
        await poll_server(settled, within=within)
    return await live_thread_count(thread_ids)


SERVER_THREAD_SQL = "SELECT CONNECTION_ID() + 0"
"""The server's thread id. ProxySQL answers the bare `SELECT CONNECTION_ID()` with an id of its own."""


async def server_thread(conn: Any) -> int:
    """The server thread the borrow runs on: what `kill_thread` and `thread_ends` take."""
    return (await conn.fetch_all(SERVER_THREAD_SQL, None))[0][0]


async def connection_id(conn: Any) -> int:
    """The id of the borrow's client connection, which must answer a query: tells two borrows of one
    connection from two connections. Without a proxy it is the server thread. Behind one the thread
    may change between statements and serve another client next, so it is the handshake's id."""
    thread = await server_thread(conn)
    return thread if PROXY is None else conn._raw.thread_id()


async def thread_exists(thread_id: int) -> bool:
    if VENDOR == "mysql":
        sql = "SELECT COUNT(*) FROM performance_schema.processlist WHERE id = %s"
    else:
        sql = "SELECT COUNT(*) FROM information_schema.processlist WHERE id = %s"
    return bool(await admin_scalar(sql, (thread_id,)))


async def running_thread(marker: str) -> int | None:
    """The server thread that runs a statement containing `marker` (the admin query that looks for it
    carries the marker too and is excluded)."""
    if VENDOR == "mysql":
        sql = "SELECT MAX(id) FROM performance_schema.processlist WHERE info LIKE %s AND id <> CONNECTION_ID()"
    else:
        sql = "SELECT MAX(id) FROM information_schema.processlist WHERE info LIKE %s AND id <> CONNECTION_ID()"
    return await admin_scalar(sql, (f"%{marker}%",))


async def statement_running(marker: str) -> bool:
    """True while a statement containing `marker` runs on the server."""
    return await running_thread(marker) is not None


# Whether a server thread waits for a row lock, read from views InnoDB builds on every query. Not
# `information_schema.innodb_trx`: InnoDB refreshes that cache only when nobody read it for 0.1 s,
# so any other session polling it (a parallel checkout on the shared server) keeps it stale.
_MYSQL_LOCK_WAIT_SQL = (
    "SELECT COUNT(*) FROM performance_schema.data_lock_waits w "
    "JOIN performance_schema.threads t ON t.THREAD_ID = w.REQUESTING_THREAD_ID "
    "WHERE t.PROCESSLIST_ID = %s"
)
_TRANSACTION_BLOCK = re.compile(r"^---TRANSACTION ", re.MULTILINE)
_THREAD_ID = re.compile(r"(?:MySQL|MariaDB) thread id (\d+),")  # MariaDB names itself
# The state line of a waiting transaction (not the text of its statement, which may say anything).
_LOCK_WAIT_STATE = re.compile(r"^LOCK WAIT ", re.MULTILINE)


def lock_waiting_threads(innodb_status: str) -> set[int]:
    """The thread ids of the transactions `SHOW ENGINE INNODB STATUS` lists in `LOCK WAIT`."""
    waiting = set()
    for block in _TRANSACTION_BLOCK.split(innodb_status)[1:]:
        found = _THREAD_ID.search(block)
        if found is not None and _LOCK_WAIT_STATE.search(block):
            waiting.add(int(found.group(1)))
    return waiting


async def waits_for_a_row_lock(thread_id: int) -> bool:
    """True while `thread_id` waits for a row lock: `performance_schema.data_lock_waits` on MySQL;
    on MariaDB (performance_schema off) the transaction list of `SHOW ENGINE INNODB STATUS`. That
    output is truncated when it is very large, so under a very heavy shared load the waiter could
    be cut off: the caller then times out (a visible failure, never a silent pass)."""
    if VENDOR == "mysql":
        return bool(await admin_scalar(_MYSQL_LOCK_WAIT_SQL, (thread_id,)))
    rows = await admin_query("SHOW ENGINE INNODB STATUS")
    return thread_id in lock_waiting_threads(rows[0][2])


async def thread_ends(thread_id: int, *, within: float = 5.0) -> bool:
    """True once the server thread is gone, False when it is still there after `within` seconds."""

    async def gone() -> bool:
        return not await thread_exists(thread_id)

    try:
        await poll_server(gone, within=within)
    except TimeoutError:
        return False
    return True


async def kill_thread(thread_id: int) -> bool:
    await admin_query(f"KILL {int(thread_id)}")
    return await thread_ends(thread_id)


async def settled_stats(driver: Any, *, min_idle: int = 0, within: float = 5.0) -> PoolStats:
    """Pool counters once nothing is in use or waiting and `min_idle` connections are idle.

    Returns the current counters when that does not happen within `within` seconds.
    """

    async def idle() -> bool:
        stats = driver.pool_stats()
        return stats.in_use == 0 and stats.waiting == 0 and stats.idle >= min_idle

    with suppress(TimeoutError):
        await wait_until(idle, within=within)
    return driver.pool_stats()


@dataclass(frozen=True)
class Timed[T]:
    value: T | None
    error: BaseException | None
    elapsed: float


async def timed(coro: Any, *, limit: float = 8.0) -> Timed[Any]:
    """Await `coro` with a safety limit; capture its value or exception and the elapsed time."""
    import asyncio

    started = time.monotonic()
    try:
        async with asyncio.timeout(limit):
            value = await coro
    except Exception as exc:
        return Timed(None, exc, time.monotonic() - started)
    return Timed(value, None, time.monotonic() - started)


@contextmanager
def tracked_direct_connections() -> Generator[list[Any]]:
    """Every connection the driver opens directly in open() (probe and warm-up)."""
    from asyncopation.drivers.mysql import driver as driver_module

    real = driver_module._connect_raw
    seen: list[Any] = []

    async def recording(*args: Any, **kwargs: Any) -> Any:
        conn = await real(*args, **kwargs)
        seen.append(conn)
        return conn

    with mock.patch.object(driver_module, "_connect_raw", recording):
        yield seen


def installed_asyncmy_in_range() -> bool:
    """The installed asyncmy satisfies the `asyncmy>=0.3.0,<0.4` pin (pyproject)."""
    from importlib.metadata import version

    from packaging.version import Version

    return Version("0.3.0") <= Version(version("asyncmy")) < Version("0.4")

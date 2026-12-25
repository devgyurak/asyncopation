"""ProxySQL measurement scenarios (issue #89): what asyncmy's sessions become behind a proxy that
multiplexes. The PgBouncer counterpart is `tests/support/proxy.py`.

Every scenario only *observes* and returns an outcome; `tests/integration/proxy/proxysql/` asserts
what was measured. The driver under test and raw asyncmy clients (`proxy_client`) go through the
proxy; the admin helpers of `tests/support/mysql_env.py` ask the server directly.

A *thread* is a session on the database server, a *client id* the id ProxySQL gives a client (the
handshake's). ProxySQL answers the bare statement `SELECT CONNECTION_ID()` with the client id, so the
thread is always read with `SERVER_THREAD_SQL`.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
from typing import Any

import asyncmy
from django.db import connections

from harness.settings import VENDOR
from tests.support.aio import wait_until
from tests.support.e2e_server import _root_connection, grant_on_database_sql
from tests.support.executors.ops import raised_by
from tests.support.live_backend import series_sql
from tests.support.logs import captured_logs
from tests.support.mysql_contract_failures import dirty_count, dirty_count_settled
from tests.support.mysql_env import (
    SERVER_THREAD_SQL,
    admin_query,
    build_my_driver,
    insert_named,
    open_my_driver,
    poll_server,
    running_thread,
    server_thread,
    statement_running,
    thread_ends,
)
from tests.support.run_users import run_user_name

SINGLE = {"min_size": 1, "max_size": 1, "timeout": 10}
ADMIN_PORT = {"mysql": 23318, "mariadb": 23319}.get(VENDOR, 0)
_LOCK = "asyncopation_proxysql"
# What the measurements change at run time, as docker/proxysql/<server>.cnf leaves it.
CONFIGURED = {
    "mysql-kill_backend_connection_when_disconnect": "true",
    "mysql-multiplexing": "true",
    "mysql-threshold_resultset_size": "4194304",
}
_PASSWORD = "asyncopation"


# --------------------------------------------------------------------------- the proxy itself
@asynccontextmanager
async def _connected(**overrides: Any) -> AsyncGenerator[Any]:
    client = await asyncmy.connect(**{**build_my_driver()._config.conn_kwargs, **overrides})
    try:
        yield client
    finally:
        with suppress(Exception):  # a client the measurement broke
            await client.ensure_closed()


def proxy_client() -> contextlib.AbstractAsyncContextManager[Any]:
    """A raw asyncmy connection through the proxy that logs in as the driver's do: ProxySQL hands a
    server connection only to clients with the same capability flags (`CLIENT_FOUND_ROWS`)."""
    return _connected()


async def rows(client: Any, sql: str) -> list[tuple[Any, ...]]:
    async with client.cursor() as cursor:
        await cursor.execute(sql)
        return [tuple(row) for row in await cursor.fetchall()]


async def thread_of(client: Any) -> int:
    return (await rows(client, SERVER_THREAD_SQL))[0][0]


async def admin_console(*statements: str) -> list[tuple[Any, ...]]:
    """Statements on the ProxySQL admin port; the rows of the last one."""
    login = {
        "port": ADMIN_PORT,
        "user": "asyncopation_admin",
        "database": None,
        "init_command": None,
    }
    async with _connected(**login) as console:
        for statement in statements[:-1]:
            await rows(console, statement)
        return await rows(console, statements[-1])


def _assignments(values: dict[str, str]) -> list[str]:
    return [f"SET {name}='{value}'" for name, value in values.items()] + [
        "LOAD MYSQL VARIABLES TO RUNTIME"
    ]


@asynccontextmanager
async def proxy_variables(**values: str) -> AsyncGenerator[None]:
    """`mysql-<name>` set for the block, then every variable as configured."""
    try:
        await admin_console(*_assignments({f"mysql-{name}": v for name, v in values.items()}))
        yield
    finally:
        await admin_console(*_assignments(CONFIGURED))


async def runtime_variables() -> dict[str, str]:
    names = ", ".join(f"'{name}'" for name in CONFIGURED)
    found = await admin_console(
        "SELECT variable_name, variable_value FROM runtime_global_variables "
        f"WHERE variable_name IN ({names})"
    )
    return dict(found)


async def running_version() -> str:
    """`3.0.14` of `3.0.14-<build>`."""
    return (await admin_console("SELECT @@admin-version"))[0][0].split("-")[0]


@contextmanager
def hold_measurement_lock() -> Generator[bool]:
    """A named lock on the database server for a whole run; yields whether it was free. The
    measurements change ProxySQL-wide variables and count its server connections."""
    with contextlib.closing(_root_connection()) as holder:
        cursor = holder.cursor()
        cursor.execute("SELECT GET_LOCK(%s, 0)", [_LOCK])
        yield cursor.fetchone()[0] == 1  # closing the session releases it


async def measurement_lock_is_free() -> bool:
    return (await admin_query("SELECT IS_FREE_LOCK(%s)", (_LOCK,)))[0][0] == 1


def reset_proxy_state() -> None:
    """The configured variables, whatever an aborted earlier run left. Sessions need no reset: nothing
    a client sets reaches the next one. Synchronous, like the fixture that calls it."""
    asyncio.run(admin_console(*_assignments(CONFIGURED)))


def release_proxy_servers() -> None:
    """Django's own connections; MySQL and MariaDB drop a database other sessions are in."""
    connections.close_all()


# --------------------------------------------------------------------------- session state
@asynccontextmanager
async def thread_taken(thread: int, set_sql: str | None = None) -> AsyncGenerator[Any]:
    """Other clients (each runs `set_sql` first) open transactions until one of them runs on `thread`,
    and keep them open; the one that got it, or `None`. ProxySQL gives a client any free connection, or
    one whose session has the same variables set, so as many clients ask as it has connections. They stay
    behind as free connections of the proxy for 10 s, of at most 100."""
    connected = await admin_console(
        "SELECT SUM(ConnUsed) + SUM(ConnFree) FROM stats_mysql_connection_pool"
    )
    async with contextlib.AsyncExitStack() as stack:
        for _ in range(int(connected[0][0]) + 1):
            client = await stack.enter_async_context(proxy_client())
            if set_sql is not None:
                await rows(client, set_sql)
            await client.begin()
            if await thread_of(client) == thread:
                yield client
                return
        yield None


@dataclass(frozen=True)
class StateHandoff:
    """A client changes session state and goes idle. Another one takes the thread it ran on, if the
    proxy lets it go, and then every client is asked for the state."""

    held: int
    """Server connections the idle client keeps."""
    taken: bool
    moved: bool
    """The owner's next statement ran on another thread."""
    owner: Any
    taker: Any
    other: Any
    """What a client that never set anything has."""


async def state_handoff(set_sql: str, probe: str, taker_sql: str | None = None) -> StateHandoff:
    """The clients that ask for the thread run `taker_sql` first (ProxySQL gives them a connection on
    which the same variables are set). `probe` runs last: a statement with an `@` pins its client."""
    base = await _threads_in_use()
    async with proxy_client() as owner, proxy_client() as other:
        await rows(owner, set_sql)
        first = await thread_of(owner)
        held = await _threads_in_use() - base
        async with thread_taken(first, taker_sql) as taker:
            second, owned = (await rows(owner, f"SELECT CONNECTION_ID() + 0, ({probe})"))[0]
            taken = None if taker is None else (await rows(taker, probe))[0][0]
            plain = (await rows(other, probe))[0][0]
    return StateHandoff(held, taker is not None, second != first, owned, taken, plain)


# --------------------------------------------------------------------------- pins
@dataclass(frozen=True)
class PinThreads:
    client_id: int
    first: int
    taken: bool
    """Another client got the first thread between the two statements."""
    second: int


async def pin_threads(*, transactional: bool) -> PinThreads:
    """Two statements of one borrow, while other clients ask for its thread in between."""
    async with open_my_driver(pool=SINGLE) as driver, driver.connection() as connection:
        if transactional:
            await connection.begin()
        first = await server_thread(connection)
        async with thread_taken(first) as taken:
            second = await server_thread(connection)
        if transactional:
            await connection.rollback()
        return PinThreads(connection._raw.thread_id(), first, taken is not None, second)


async def bare_connection_id() -> tuple[int, int, int]:
    """The handshake's id, what `SELECT CONNECTION_ID()` says, and the server's thread."""
    async with proxy_client() as client:
        bare = (await rows(client, "SELECT CONNECTION_ID()"))[0][0]
        return client.thread_id(), bare, await thread_of(client)


# --------------------------------------------------------------------------- cancellation
@dataclass(frozen=True)
class Cancelled:
    stopped: bool
    """The statement was gone from the server within 2 s (it sleeps for 6)."""
    thread_lives: bool
    """Its thread is still on the server once the statement is gone."""
    client_kept: bool
    written: tuple[int, int]
    """The transaction's rows as a READ UNCOMMITTED reader sees them, before the cancel and after."""


async def cancel_a_statement(table: str, *, transactional: bool) -> Cancelled:
    """A borrow writes a row (in a transaction if asked), then its sleeping statement is cancelled."""
    marker = f"proxysql_{time.monotonic_ns()}"

    async def work() -> None:
        async with driver.connection() as connection:
            if transactional:
                await connection.begin()
                await insert_named(connection, table, "written")
            raws.append(connection._raw)
            await connection.execute(f"SELECT SLEEP(6), '{marker}'", None)

    async def running() -> bool:
        return task.done() or await statement_running(marker)

    async def gone() -> bool:
        return not await statement_running(marker)

    raws: list[Any] = []
    async with open_my_driver(pool=SINGLE) as driver:
        task = asyncio.create_task(work())
        await poll_server(running, within=10)
        thread = await running_thread(marker)
        if thread is None:
            raise RuntimeError("the statement ended before it was cancelled")
        before = await dirty_count(table, "written")
        task.cancel()
        await asyncio.wait([task])
        stopped = await raised_by(poll_server(gone, within=2)) is None
        await poll_server(gone, within=10)
        after = await dirty_count_settled(table, "written")
        lives = not await thread_ends(thread, within=2)
        return Cancelled(stopped, lives, raws[0].connected, (before, after))


# --------------------------------------------------------------------------- KILL
@dataclass(frozen=True)
class Killed:
    error: str
    """What the client that sent the KILL got: `"ok"` or the exception's class name."""
    target_lives: bool
    """The client whose session was meant still answers."""


async def _answers(client: Any) -> bool:
    return await raised_by(rows(client, "SELECT 1")) is None


async def _stops_answering(client: Any, *, within: float) -> bool:
    """Not `wait_until`: its timeout would cancel a question on its way, which breaks the client too."""
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if not await _answers(client):
            return True
        await asyncio.sleep(0.05)
    return False


async def _client_ids() -> set[int]:
    """Every client of the proxy: ours, Django's own connection and those of other programs."""
    found = await admin_console("SELECT SessionID FROM stats_mysql_processlist")
    return {int(row[0]) for row in found}


async def _kill(killer: Any, number: int) -> str:
    error = await raised_by(rows(killer, f"KILL CONNECTION {number}"))
    return "ok" if error is None else type(error).__name__


async def kill_through_the_proxy(by: str) -> Killed:
    """`KILL CONNECTION` with the number of the target's `thread` or `client` id."""
    async with proxy_client() as target, proxy_client() as killer:
        await target.begin()
        thread = await thread_of(target)
        clients = await _client_ids()
        if not {target.thread_id(), killer.thread_id()} <= clients:
            raise RuntimeError(f"the proxy does not list its clients: {sorted(clients)}")
        if thread in clients:  # the KILL would find a client
            raise RuntimeError(f"thread {thread} has the number of a client: run the test again")
        error = await _kill(killer, thread if by == "thread" else target.thread_id())
        return Killed(error, not await _stops_answering(target, within=2))


@asynccontextmanager
async def _own_user() -> AsyncGenerator[str]:
    """A user of this run on the server and on the proxy, with no other session."""
    user = run_user_name("aokill_", time.time())
    database = connections["default"].settings_dict["NAME"]
    with contextlib.closing(_root_connection()) as root:
        cursor = root.cursor()
        try:
            cursor.execute("CREATE USER %s@'%%' IDENTIFIED BY %s", [user, _PASSWORD])
            cursor.execute(grant_on_database_sql(database), [user])
            await admin_console(
                f"INSERT INTO mysql_users (username, password) VALUES ('{user}', '{_PASSWORD}')",
                "LOAD MYSQL USERS TO RUNTIME",
            )
            yield user
        finally:
            await admin_console(
                f"DELETE FROM mysql_users WHERE username = '{user}'", "LOAD MYSQL USERS TO RUNTIME"
            )
            cursor.execute("DROP USER IF EXISTS %s@'%%'", [user])


@dataclass(frozen=True)
class KillOption:
    enabled: bool
    sent: int
    warnings: list[str]


async def open_with_kill_on_cancel() -> KillOption:
    """The driver with `kill_on_cancel` opens through the proxy, borrows and drops a connection."""
    with captured_logs("asyncopation.drivers.mysql") as records:
        async with _own_user() as user:
            overrides = {
                "USER": user,
                "PASSWORD": _PASSWORD,
                "ASYNCOPATION": {"kill_on_cancel": True, "pool": {"min_size": 1, "max_size": 2}},
            }
            async with open_my_driver(overrides=overrides) as driver:
                async with driver.connection() as connection:
                    connection._raw.close()
                killer = driver._killer
                return KillOption(
                    killer._enabled,
                    len(killer._pending),
                    [record.getMessage() for record in records if record.levelname == "WARNING"],
                )


# --------------------------------------------------------------------------- lost sessions
@dataclass(frozen=True)
class Lost:
    error: BaseException | None
    disconnect: bool
    client_connected: bool


async def lose_the_thread(when: str) -> Lost:
    """The thread of a borrow is killed on the server while the borrow is `idle`, or in a transaction
    before the next `statement` or the `commit`."""
    async with open_my_driver(pool=SINGLE) as driver, driver.connection() as connection:
        if when != "idle":
            await connection.begin()
        thread = await server_thread(connection)
        await admin_query(f"KILL {thread}")
        if not await thread_ends(thread):
            raise RuntimeError(f"thread {thread} survived its KILL")
        step: Callable[[], Awaitable[Any]] = (
            connection.commit if when == "commit" else lambda: server_thread(connection)
        )
        error = await raised_by(step())
        disconnect = error is not None and driver.is_disconnect(error)
        return Lost(error, disconnect, connection._raw.connected)


@dataclass(frozen=True)
class ClosedInside:
    written: tuple[int, int]
    """As in `Cancelled`: before the client goes away and after."""
    reused: bool
    """Another client got its thread."""


async def close_inside_a_transaction(table: str) -> ClosedInside:
    """A client goes away in a transaction that wrote."""
    async with proxy_client() as client:
        await client.begin()
        thread = await thread_of(client)
        await rows(client, f"INSERT INTO {table} (name) VALUES ('written')")
        before = await dirty_count(table, "written")
        client.close()
    after = await dirty_count_settled(table, "written")
    async with thread_taken(thread) as taker:
        return ClosedInside((before, after), taker is not None)


# --------------------------------------------------------------------------- pools
@dataclass(frozen=True)
class PoolMapping:
    idle: int
    in_transactions: int
    after_close: int


async def _threads_in_use() -> int:
    """The least of five readings within about 100 ms. The proxy still counts the connections of a client
    that closed a few ms ago, and for some ms those it pings after a time without use."""
    readings = []
    for _ in range(5):
        await asyncio.sleep(0.02)
        used = await admin_console("SELECT SUM(ConnUsed) FROM stats_mysql_connection_pool")
        readings.append(int(used[0][0]))
    return min(readings)


async def _least_threads_in_use(base: int) -> int:
    """`_threads_in_use` beyond `base` once it is 0, or after 5 s: the proxy notices a closed client a
    little later."""

    async def none() -> bool:
        return await _threads_in_use() <= base

    await raised_by(wait_until(none, within=5))
    return await _threads_in_use() - base


async def pool_mapping(*, clients: int, busy: int) -> PoolMapping:
    """Server connections in use, beyond those of other clients, while `clients` pooled connections are
    idle, while `busy` of them are in a transaction, and once the driver is closed."""
    connections.close_all()  # Django's own may hold one
    base = await _threads_in_use()
    pool = {"min_size": clients, "max_size": clients, "timeout": 10}
    async with open_my_driver(pool=pool) as driver:
        idle = await _least_threads_in_use(base)
        async with contextlib.AsyncExitStack() as stack:
            for _ in range(busy):
                connection = await stack.enter_async_context(driver.connection())
                await connection.begin()
                await server_thread(connection)
            in_transactions = await _threads_in_use() - base
    return PoolMapping(idle, in_transactions, await _least_threads_in_use(base))


# --------------------------------------------------------------------------- streams
@dataclass(frozen=True)
class StreamStart:
    first_row_early: bool
    """The first row arrived while the server was still in the first half of the rows."""
    numbers: list[int]


async def stream_start(*, width: int) -> StreamStart:
    """An unbuffered stream of 40 rows of `width` bytes, which the server makes in 4 s."""
    count, pause = 40, 0.1
    sql = f"SELECT n, REPEAT('x', {width}), SLEEP({pause}) FROM ({series_sql(count)}) AS s"
    async with open_my_driver(pool=SINGLE) as driver, driver.connection() as connection:
        started = time.monotonic()
        arrived: list[float] = []
        numbers: list[int] = []
        async with connection.stream(sql, None, 1) as chunks:
            async for chunk in chunks:
                arrived.append(time.monotonic() - started)
                numbers += [row[0] for row in chunk]
    return StreamStart(arrived[0] < count * pause / 2, numbers)


# --------------------------------------------------------------------------- the record
def recorded_version() -> str:
    """The version docker-compose.yml runs (`proxysql/proxysql:<version>-debian`, both services)."""
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text()
    versions = {
        line.split(":")[-1].removesuffix("-debian")
        for line in compose.splitlines()
        if "image: proxysql/proxysql:" in line
    }
    return " and ".join(sorted(versions))

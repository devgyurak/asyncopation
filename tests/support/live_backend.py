"""The server side of the live connection tests on every backend (#7b, #157).

The executor and hook scenarios run the same steps on every backend. Each backend observes them
through its own session view:

* PostgreSQL: `pg_stat_activity`. A test's sessions carry a unique `application_name`.
* MySQL / MariaDB: the processlist (`performance_schema` on MySQL; MariaDB ships with
  `performance_schema` off, so it uses `information_schema`). MySQL has no `application_name`, so a
  test's sessions are the server thread ids asyncmy's pool opened while the test ran
  (`mysql_env.tracked_pool_threads`).
* Oracle: `v$session`, which only an administrator may read (`oracle_admin`). A test's sessions are
  those the driver opened while the test ran.

A cancelled statement keeps running on MySQL / MariaDB: asyncmy closes the socket and sends no
`KILL` (ADR-0003 Decision 7). `SLEEP()` checks the connection about every 5 s and then returns. So
the slow statement is short there, and a check for "no session left" polls for up to
`SESSIONS_SETTLE_WITHIN` seconds: the sleep, the time the server takes to notice, and a margin.
On Oracle too: the server finishes a sleep whose client has gone.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Sequence
from dataclasses import dataclass, field
from typing import Any

from harness.settings import PROXY, VENDOR
from tests.support import oracle_admin
from tests.support.aio import wait_until
from tests.support.bare_select import FROM_NO_TABLE as _FROM
from tests.support.oracle_admin import SESSION_OF_ORACLE
from tests.support.oracle_sleep import SLEEP_FUNCTION

IS_MYSQL_FAMILY = VENDOR in ("mysql", "mariadb")
IS_ORACLE = VENDOR == "oracle"

# Slow enough that a 0.5 s deadline or a cancel always lands mid-statement. On MySQL / MariaDB it
# and Oracle it is short because the server finishes a cancelled statement (see the module docstring).
SLOW_SECONDS = 30 if VENDOR == "postgresql" else 3
SESSIONS_SETTLE_WITHIN = 10.0 if VENDOR == "postgresql" else 15.0
# Behind a transaction pooler the server sessions keep the last client's `application_name`, so a
# test's count never settles to 0 (issue #89; the tests asserting it are CLIENT_BOUND_TO_BACKEND):
# scenarios that report it alongside other outcomes do not wait the full bound there.
_COUNT_SETTLE_WITHIN = 1.0 if PROXY == "pgbouncer-transaction" else SESSIONS_SETTLE_WITHIN

# `+ 0`: ProxySQL answers the bare `SELECT CONNECTION_ID()` with an id of its own (issue #89).
_BACKEND_ID = {
    "postgresql": "pg_backend_pid()",
    "mysql": "CONNECTION_ID() + 0",
    "mariadb": "CONNECTION_ID() + 0",
    "oracle": SESSION_OF_ORACLE,
}[VENDOR]
BACKEND_ID_SQL = f"SELECT {_BACKEND_ID}{_FROM}"
# The session's own transaction state, read on the server. Not `information_schema.innodb_trx`:
# InnoDB refreshes that cache only when nobody read it for 0.1 s, so with other sessions polling
# it (parallel worktrees on the shared server) it can show a state from before BEGIN or ROLLBACK.
# On PostgreSQL the transaction must already have run a statement (in autocommit every statement is
# its own transaction).
IN_TRANSACTION_SQL = {
    "postgresql": (
        "SELECT xact_start < query_start FROM pg_stat_activity WHERE pid = pg_backend_pid()"
    ),
    # `events_transactions_current` is on by default in MySQL 8.4 (an uncached view).
    "mysql": (
        "SELECT COUNT(*) > 0 FROM performance_schema.events_transactions_current e "
        "JOIN performance_schema.threads t USING (THREAD_ID) "
        "WHERE t.PROCESSLIST_ID = CONNECTION_ID() AND e.STATE = 'ACTIVE'"
    ),
    # MariaDB ships with `performance_schema` off; its session variable says the same.
    "mariadb": "SELECT @@in_transaction",
    # A transaction that has only read has no id.
    "oracle": "SELECT NVL2(DBMS_TRANSACTION.LOCAL_TRANSACTION_ID, 1, 0) FROM DUAL",
}[VENDOR]
PROCESSLIST = (
    "performance_schema.processlist" if VENDOR == "mysql" else "information_schema.processlist"
)
_SLEEP_CALL = {
    "postgresql": "pg_sleep",
    "mysql": "SLEEP",
    "mariadb": "SLEEP",
    "oracle": SLEEP_FUNCTION,
}[VENDOR]
# `SELECT` of a parameter that the server reads as an integer, and of ten times it.
_INT_PARAM = {
    "postgresql": "%s::int",
    "mysql": "CAST(%s AS SIGNED)",
    "mariadb": "CAST(%s AS SIGNED)",
    "oracle": "CAST(%s AS NUMBER(9))",
}[VENDOR]
INT_SQL = f"SELECT {_INT_PARAM}{_FROM}"
TEN_TIMES_INT_SQL = f"SELECT {_INT_PARAM} * 10{_FROM}"
# The text of the statement the session is running, as the server received it (MySQL / MariaDB
# keep a leading comment in the processlist `INFO`, as PostgreSQL does in `current_query()`).
CURRENT_QUERY_SQL = (
    f"SELECT INFO FROM {PROCESSLIST} WHERE ID = CONNECTION_ID()"
    if IS_MYSQL_FAMILY
    else "SELECT current_query()"
)
# `WITH RECURSIVE` stops at 1000 rows on MySQL (`cte_max_recursion_depth`) and MariaDB
# (`max_recursive_iterations`).
_MAX_SERIES = 1000


def new_marker() -> str:
    """A token for the text of one statement (found on the server by `statements_running`)."""
    return f"asyncopation-live-{uuid.uuid4().hex}"


def slow_sql(marker: str | None = None, seconds: float = SLOW_SECONDS) -> str:
    """A statement that sleeps `seconds` once. Its text carries `marker` as a string literal."""
    token = marker or new_marker()
    return f"SELECT {_SLEEP_CALL}({seconds}), '{token}'{_FROM}"


def backend_id_after_sleep_sql(seconds: float) -> str:
    """One row: the statement's server session, after sleeping `seconds`."""
    return f"SELECT {_BACKEND_ID}, {_SLEEP_CALL}({seconds}){_FROM}"


def series_sql(count: int) -> str:
    """`SELECT` of the integers 1..`count` in one column, in order, on every backend."""
    if not 1 <= count <= _MAX_SERIES:
        raise ValueError(f"series_sql() supports 1..{_MAX_SERIES} rows, got {count}")
    if IS_ORACLE:
        return f"SELECT LEVEL AS n FROM DUAL CONNECT BY LEVEL <= {count}"
    return (
        f"WITH RECURSIVE series (n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM series "
        f"WHERE n < {count}) SELECT n FROM series ORDER BY n"
    )


async def backend_id(executor: Any) -> int:
    """The server session (PostgreSQL backend pid, MySQL thread id) of an executor's connection."""
    return (await executor.fetch_all(BACKEND_ID_SQL, None))[0][0]


def pinned_client(executor: Any) -> Any:
    """The driver's own connection object (psycopg, asyncmy, our session on Oracle) under a pinned executor: the
    client connection, which a backend id does not identify behind a pooler (issue #89)."""
    connection = executor._connection
    if IS_ORACLE:
        return connection._session  # says itself whether it is connected
    return connection._raw  # the other drivers' connection wrappers keep it there


def client_is_open(raw: Any) -> bool:
    """Not closed by the driver: psycopg's `closed` false, `connected` true for asyncmy and our session on Oracle."""
    return not (bool(getattr(raw, "closed", False)) or getattr(raw, "connected", True) is False)


async def in_open_transaction(executor: Any, *, changed: bool = False) -> bool:
    """True when the executor's session is inside a transaction that already ran a statement.

    On Oracle a transaction begins with the first change. Only one that ``changed`` something can be seen on the
    server; otherwise it is what the server is told with every statement, one is run: whether to commit it."""
    if IS_ORACLE and not changed:
        await executor.fetch_all(f"SELECT 1{_FROM}", None)
        return not pinned_client(executor).raw.autocommit
    return bool((await executor.fetch_all(IN_TRANSACTION_SQL, None))[0][0])


# --------------------------------------------------------------------------- admin connection
async def admin_scalar(sql: str, params: Sequence[Any] | None = None) -> Any:
    """One value from a separate admin connection (never one of the pools under test)."""
    if IS_ORACLE:
        return await oracle_admin.admin_scalar(sql, params)
    if IS_MYSQL_FAMILY:
        from tests.support import mysql_env

        return await mysql_env.admin_scalar(sql, params)
    from tests.support.drivers import admin

    return await admin.admin_scalar(sql, params)


@contextlib.asynccontextmanager
async def admin_session() -> AsyncGenerator[None]:
    """One admin connection for every admin query of this task while active (polling loops)."""
    if IS_ORACLE:
        session = oracle_admin.admin_session()
    elif IS_MYSQL_FAMILY:
        from tests.support import mysql_env

        session = mysql_env.admin_session()
    else:
        from tests.support.drivers import admin

        session = admin.admin_session()
    async with session:
        yield


async def poll_server(predicate: Callable[[], Awaitable[bool]], *, within: float = 5.0) -> None:
    """`wait_until` for a predicate that asks the server: one admin connection for the whole wait
    (a new TCP connection per 50 ms poll runs out of local ports under parallel runs)."""
    async with admin_session():
        await wait_until(predicate, within=within)


@dataclass(frozen=True)
class PollEnding:
    error: type[BaseException] | None  # what `poll_server` raised
    polls: int
    sessions: list[int]  # the distinct server sessions the predicate's admin queries ran on
    session_ended: bool  # that admin session is gone once `poll_server` is done


async def poll_server_ending(ending: str) -> PollEnding:
    """`poll_server` with a predicate that records the admin session each poll runs on, ended by
    a timeout (`"timeout"`), by the predicate raising on its third poll (`"raises"`) or by a
    cancel after the third poll (`"cancelled"`)."""
    seen: list[int] = []

    async def predicate() -> bool:
        seen.append(int(await admin_scalar(BACKEND_ID_SQL)))
        if ending == "raises" and len(seen) == 3:
            raise RuntimeError("the predicate failed")
        return False

    task = asyncio.ensure_future(poll_server(predicate, within=1.0 if ending == "timeout" else 10))
    if ending == "cancelled":

        async def polled_three_times() -> bool:
            return len(seen) >= 3 or task.done()

        await wait_until(polled_three_times)
        task.cancel()
    await asyncio.wait([task])
    error: type[BaseException] | None = asyncio.CancelledError
    if not task.cancelled():
        exc = task.exception()
        error = None if exc is None else type(exc)
    ended = await backend_ends(seen[0])
    return PollEnding(error, len(seen), sorted(set(seen)), ended)


async def statements_running(marker: str) -> int:
    """How many statements with the literal `marker` other sessions run on the server now."""
    if IS_ORACLE:
        return await oracle_admin.oracle_statements_running(marker)
    if IS_MYSQL_FAMILY:
        sql = f"SELECT COUNT(*) FROM {PROCESSLIST} WHERE info LIKE %s AND id <> CONNECTION_ID()"
    else:
        sql = (
            "SELECT COUNT(*) FROM pg_stat_activity"
            " WHERE state = 'active' AND query LIKE %s AND pid <> pg_backend_pid()"
        )
    return int(await admin_scalar(sql, (f"%{marker}%",)))


async def waits_for_a_lock(backend: int) -> bool:
    """Whether the server session (`backend_id`) waits for a row that another transaction changed."""
    if IS_ORACLE:
        return await oracle_admin.oracle_session_waits(backend)
    if IS_MYSQL_FAMILY:
        from tests.support import mysql_env

        return await mysql_env.waits_for_a_row_lock(backend)
    sql = "SELECT COUNT(*) FROM pg_stat_activity WHERE pid = %s AND wait_event_type = 'Lock'"
    return bool(await admin_scalar(sql, (backend,)))


async def backend_ends(backend: int, *, within: float = SESSIONS_SETTLE_WITHIN) -> bool:
    """True once the server session is gone, False when it is still there after `within` s."""
    if IS_ORACLE:
        return await oracle_admin.oracle_session_ends(backend, within=within)
    if IS_MYSQL_FAMILY:
        from tests.support import mysql_env

        return await mysql_env.thread_ends(backend, within=within)
    from tests.support.drivers import admin

    return await admin.backend_ends(backend, within=within)


async def terminate_backend(backend: int) -> bool:
    """End a server session from the admin connection (`pg_terminate_backend` / `KILL` / `DISCONNECT SESSION`)."""
    if IS_ORACLE:
        return await oracle_admin.end_oracle_session(backend)
    if IS_MYSQL_FAMILY:
        from tests.support import mysql_env

        return await mysql_env.kill_thread(backend)
    from tests.support.drivers import admin

    return await admin.terminate_backend(backend)


# --------------------------------------------------------------------------- a test's sessions
@dataclass
class Sessions:
    """The server sessions a test's pool opened: tagged by `application_name` on PostgreSQL,
    recorded by thread id on MySQL / MariaDB and by SID and serial number on Oracle. On MySQL / MariaDB that is the pool's connections
    only: the one the driver's `open()` makes to read the server data (`asyncmy.connect`, closed
    before `open()` returns) is not recorded, since the admin connection that counts goes through
    the same function."""

    application_name: str | None = None
    thread_ids: list[int] = field(default_factory=list)
    oracle_sessions: list[tuple[int, int]] = field(default_factory=list)

    async def count(self) -> int:
        if self.application_name is None:
            from tests.support import mysql_env

            # nothing to count would make "no session left" pass trivially
            if not self.thread_ids and not self.oracle_sessions:
                raise AssertionError("the pool opened no connection while the test ran")
            if self.oracle_sessions:
                return await oracle_admin.live_oracle_sessions(self.oracle_sessions)
            return await mysql_env.live_thread_count(self.thread_ids)
        from tests.support.lifecycle.postgres import server_connections

        return await server_connections(self.application_name)

    async def after_settling(self, within: float = _COUNT_SETTLE_WITHIN) -> int:
        """`count()` once it reached 0, or its last value after `within` seconds."""

        async def none_left() -> bool:
            return await self.count() == 0

        with contextlib.suppress(TimeoutError):
            await poll_server(none_left, within=within)
        return await self.count()


@contextlib.contextmanager
def tagged_sessions(alias: str = "default") -> Generator[Sessions]:
    """Make the sessions `alias`'s pool opens from now on countable (see `Sessions`)."""
    if IS_ORACLE:
        with oracle_admin.tracked_oracle_sessions() as sessions:
            yield Sessions(oracle_sessions=sessions)
        return
    if IS_MYSQL_FAMILY:
        from tests.support import mysql_env

        with mysql_env.tracked_pool_threads() as thread_ids:
            yield Sessions(thread_ids=thread_ids)
        return
    from tests.support.lifecycle.postgres import application_name_override, new_application_name

    name = new_application_name()
    with application_name_override(name, alias):
        yield Sessions(application_name=name)


def forget_wrapper(alias: str = "default") -> None:
    """Drop the compile wrapper `setup()` injected for `alias`."""
    if IS_ORACLE:
        from asyncopation.compile import oracle

        oracle._WRAPPERS.pop(alias, None)
        return
    if IS_MYSQL_FAMILY:
        from tests.support.lifecycle import mysql

        mysql.forget_wrapper(alias)
        return
    from tests.support.lifecycle import postgres

    postgres.forget_wrapper(alias)


def live_engine() -> str:
    """The engine key of the configured backend (the spy wraps the real engine)."""
    from tests.support.lifecycle.fakes import PG_ENGINE
    from tests.support.lifecycle.mysql import MY_ENGINE
    from tests.support.oracle_engine import ORACLE_ENGINE

    if IS_ORACLE:
        return ORACLE_ENGINE
    return MY_ENGINE if IS_MYSQL_FAMILY else PG_ENGINE


# --------------------------------------------------------------------------- slow streams
# The bound the stream-exit scenarios lower `STREAM_CLOSE_WAIT` and the MySQL / MariaDB drain bound
# (`_RECOVERY_TIMEOUT`) to.
LOWERED_BOUND = 0.2
_WIDE = "REPEAT('x', 40000)" if IS_MYSQL_FAMILY else "repeat('x', 40000)"


def paced_rows_sql(rows: int, pause: float) -> str:
    """`rows` wide rows (`rows` <= 1000), the server pausing `pause` s before each (a slow
    producer: draining what is left takes about `rows * pause` s on MySQL / MariaDB, while
    PostgreSQL and Oracle close their cursor at once)."""
    if IS_ORACLE:  # 4000 characters are the most of a text that is no LOB
        wide = "RPAD('x', 4000, 'x')"
        return f"SELECT n, {wide}, {SLEEP_FUNCTION}({pause}) FROM ({series_sql(rows)})"
    if IS_MYSQL_FAMILY:
        return f"SELECT n, {_WIDE}, SLEEP({pause}) FROM ({series_sql(rows)}) AS s"
    return f"SELECT n, {_WIDE}, pg_sleep({pause}) FROM generate_series(1, {rows}) AS n"


# Five rows: read with chunks of ten, the first read reaches the end of the result.
SHORT_STREAM_SQL = series_sql(5)
# Draining what is left after the first row takes about 1 s / about 5 s on MySQL / MariaDB.
ONE_SECOND_DRAIN_SQL = paced_rows_sql(50, 0.02)
FIVE_SECOND_DRAIN_SQL = paced_rows_sql(50, 0.1)
# The MySQL / MariaDB driver's logger (the WARNING of a drain past its bound).
MYSQL_DRIVER_LOGGER = "asyncopation.drivers.mysql"


def interrupted_sql(sql: str, seconds: float) -> str:
    """`sql` (a `SELECT`) with a server-side time limit: MySQL / MariaDB interrupt it with an error
    packet (3024 / 1969) after `seconds`, also while the client still reads its rows."""
    if VENDOR == "mysql":
        hint = f"SELECT /*+ MAX_EXECUTION_TIME({round(seconds * 1000)}) */ "
        return sql.replace("SELECT ", hint, 1)
    if VENDOR == "mariadb":
        return f"SET STATEMENT max_statement_time={seconds} FOR {sql}"
    raise ValueError(f"interrupted_sql() is for MySQL / MariaDB, not {VENDOR}")


def lower_drain_bounds(monkeypatch: Any) -> None:
    """The executor's wait for another task's stream close and (MySQL / MariaDB) the driver's drain
    bound, both lowered to `LOWERED_BOUND`."""
    monkeypatch.setattr("asyncopation.connection.executor.STREAM_CLOSE_WAIT", LOWERED_BOUND)
    if IS_MYSQL_FAMILY:
        monkeypatch.setattr(
            "asyncopation.drivers.mysql.connection._RECOVERY_TIMEOUT", LOWERED_BOUND
        )

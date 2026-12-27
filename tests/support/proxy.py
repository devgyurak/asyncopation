"""Connection-proxy measurement scenarios (issue #89): PgBouncer in session and transaction mode.

Every scenario only *observes* and returns an outcome; the tests in `tests/integration/proxy/`
assert what was measured. Three kinds of client take part:

- the driver under test, opened inside the scenario through the proxy (the harness alias
  settings with `ASYNCOPATION_DB_PROXY`);
- raw psycopg clients through the same proxy (`proxy_client`): an *observer* that looks at the
  server connection another client just released, a *holder* that keeps one inside a transaction
  so the next statement of another client must use a different one, and an *impostor* that leaves
  a same-named prepared statement or cursor on another server connection;
- the direct admin connection (`admin_query`), which observes PostgreSQL itself.

PgBouncer hands released server connections out LIFO (`server_round_robin = 0`), so in transaction
mode "the server connection a client just released" goes to the next client that asks. Scenarios
read server pids inside the statement or transaction they measure and return them, so the tests
pin that hand-off as well as its consequence. This needs a PgBouncer no other run uses at the same
time: `hold_measurement_lock` serialises runs (every integration run behind a proxy takes it).
State a scenario leaves on server connections (a role, a setting, a prepared statement, a held
cursor) is removed in a `finally` by `scrub`, which runs `RECONNECT` for the test database on the
admin console (closing every released server connection) and waits for them to go; in
transaction mode nothing else resets them (`server_reset_query` runs in session mode only).
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Iterable
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager, nullcontext, suppress
from dataclasses import dataclass
from typing import Any

import psycopg
from django.db import connections

from tests.support.aio import wait_until
from tests.support.drivers.admin import (
    RUN_ID,
    TzCase,
    admin_query,
    backend_ends,
    build_driver,
    direct_connection_params,
    open_driver,
    scratch_count,
    terminate_backend,
)
from tests.support.drivers.probes import backend_pid, in_transaction
from tests.support.executors.ops import raised_by

ALIAS = "default"
SLEEP_SECONDS = 30
SINGLE = {"min_size": 1, "max_size": 1, "timeout": 10}  # one client connection per driver
PROBE_SETTING = "asyncopation.probe"  # a custom (placeholder) setting PostgreSQL never reports
CONFIGURED_MAX_PREPARED = 200  # docker/pgbouncer/<mode>.ini
_LOCK_KEY = 89_000_001  # pg_advisory_lock key of a proxy measurement run


def _marker() -> str:
    return f"proxy_{uuid.uuid4().hex}"


def _database() -> str:
    return connections[ALIAS].settings_dict["NAME"]


def outcome_name(error: BaseException | None) -> str:
    """`"ok"` or the exception's class name (what the measurement tables record)."""
    return "ok" if error is None else type(error).__name__


def classify_rows(error: BaseException | None, rows: list[Any], expected: list[Any]) -> str:
    """`"correct"`, `"wrong:<rows>"` or the error class name."""
    if error is not None:
        return type(error).__name__
    return "correct" if rows == expected else f"wrong:{rows}"


# --------------------------------------------------------------------------- raw clients
def _proxy_params(dbname: str | None = None) -> dict[str, Any]:
    cfg = connections[ALIAS].settings_dict
    return {
        "dbname": dbname or cfg["NAME"],
        "user": cfg["USER"],
        "password": cfg["PASSWORD"],
        "host": cfg["HOST"],
        "port": cfg["PORT"],
    }


@asynccontextmanager
async def proxy_client(**kwargs: Any) -> AsyncGenerator[psycopg.AsyncConnection]:
    """A raw autocommit psycopg connection through the proxy (the alias' host and port)."""
    params: dict[str, Any] = {
        "autocommit": True,
        "prepare_threshold": None,
        **_proxy_params(),
        **kwargs,
    }
    async with await psycopg.AsyncConnection.connect(**params) as client:
        yield client


async def _execute(client: psycopg.AsyncConnection, sql: str, params: Any = None) -> Any:
    return await client.execute(sql, params)  # ty: ignore[invalid-argument-type]


async def _rows(client: psycopg.AsyncConnection, sql: str, params: Any = None) -> list[Any]:
    cursor = await _execute(client, sql, params)
    return [tuple(row) for row in await cursor.fetchall()]


async def _scalar(client: psycopg.AsyncConnection, sql: str, params: Any = None) -> Any:
    return (await _rows(client, sql, params))[0][0]


@asynccontextmanager
async def holding_a_server(client: psycopg.AsyncConnection) -> AsyncGenerator[int]:
    """Keep the server connection `client` gets next inside a transaction; yields its pid."""
    await client.execute("BEGIN")
    try:
        yield await _scalar(client, "SELECT pg_backend_pid()")
    finally:
        with suppress(psycopg.Error):  # a broken client must not hide the measured outcome
            await client.execute("ROLLBACK")


async def admin_console(sql: str) -> list[dict[str, Any]]:
    """One command on the PgBouncer admin console (database `pgbouncer`, simple protocol)."""
    async with proxy_client(**_proxy_params("pgbouncer")) as console:
        cursor = await _execute(console, sql)
        if cursor.description is None:
            return []
        names = [column.name for column in cursor.description]
        return [dict(zip(names, row, strict=True)) for row in await cursor.fetchall()]


async def _released_servers(database: str) -> int:
    servers = await admin_console("SHOW SERVERS")
    return sum(1 for s in servers if s["database"] == database and s["state"] != "active")


async def scrub(pids: Iterable[int] = ()) -> None:
    """Drop the server connections of the test database a scenario left state on (after its
    clients closed): `RECONNECT <db>` closes every released one; wait until they are gone, then
    for the known backends (terminated directly if PgBouncer still holds one)."""
    database = _database()
    await admin_console(f'RECONNECT "{database}"')

    async def none_released() -> bool:
        return await _released_servers(database) == 0

    await wait_until(none_released, within=5.0)  # TimeoutError: state may survive into later tests
    survivors = [pid for pid in sorted(set(pids)) if not await _gone_or_terminated(pid)]
    if survivors:
        raise RuntimeError(
            f"backends {survivors} survived pg_terminate_backend: their state may leak"
        )


async def _gone_or_terminated(pid: int) -> bool:
    return await backend_ends(pid, within=2.0) or await terminate_backend(pid)


# A database every run can reach: advisory locks only conflict within one database, and runs with
# isolated test databases must still exclude each other.
_LOCK_DATABASE = "postgres"


@contextmanager
def hold_measurement_lock() -> Generator[bool]:
    """Hold a session advisory lock for a whole run behind a proxy; yields whether it was free.

    Two runs at once would hand each other server connections (and the state the measurements
    set on them) and share PgBouncer-wide settings, so their results would describe neither.
    Synchronous: it is held by a session fixture outside the event loop's tests."""
    params = direct_connection_params(_LOCK_DATABASE)
    with psycopg.connect(**params, autocommit=True) as holder:
        row = holder.execute("SELECT pg_try_advisory_lock(%s)", (_LOCK_KEY,)).fetchone()
        acquired = bool(row and row[0])
        try:
            yield acquired
        finally:
            if acquired:
                holder.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_KEY,))


async def measurement_lock_is_free() -> bool:
    """Whether another connection (any test database) could take the measurement lock now."""
    params = direct_connection_params(_LOCK_DATABASE)
    async with await psycopg.AsyncConnection.connect(**params, autocommit=True) as other:
        free = await _scalar(other, "SELECT pg_try_advisory_lock(%s)", (_LOCK_KEY,))
        if free:
            await other.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_KEY,))
    return bool(free)


def release_proxy_servers() -> None:
    """Close Django's own connections and every PgBouncer server connection to the test database,
    so the database can be dropped right after a run (`--create-db`, a manual `DROP DATABASE`).
    Synchronous: it runs from session fixtures outside the event loop's tests."""
    database = _database()
    connections.close_all()
    with _sync_console() as console:
        _reconnect_and_wait(console, database, lambda row: row["database"] == database)


def reset_proxy_state() -> None:
    """At the start of a run behind a proxy (it holds the measurement lock): PgBouncer's
    configured `max_prepared_statements` and no released server connection with state an aborted
    earlier run may have left on it, for every database. Synchronous, like the lock fixture."""
    with _sync_console() as console:
        console.execute(f"SET max_prepared_statements = {CONFIGURED_MAX_PREPARED}")
        _reconnect_and_wait(console, None, lambda row: row["state"] != "active")


@contextmanager
def _sync_console() -> Generator[psycopg.Connection]:
    params: dict[str, Any] = {
        **_proxy_params("pgbouncer"),
        "autocommit": True,
        "prepare_threshold": None,
    }
    with psycopg.connect(**params) as console:
        yield console


def _reconnect_and_wait(
    console: psycopg.Connection, database: str | None, left: Callable[[dict[str, Any]], bool]
) -> None:
    """`RECONNECT` one database (all without one), then wait until no `SHOW SERVERS` row is
    `left`."""
    command = "RECONNECT" if database is None else f'RECONNECT "{database}"'
    console.execute(command)  # ty: ignore[no-matching-overload]
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        cursor = console.execute("SHOW SERVERS")
        names = [column.name for column in cursor.description or []]
        rows = [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
        if not any(left(row) for row in rows):
            return
        time.sleep(0.1)
    raise TimeoutError(f"PgBouncer still holds server connections ({command}) after 10 s")


# The versions docs/proxy-measurements.md records (Setup). An upgrade fails the version tests on
# purpose: re-run `make test-proxy`, then update the record's rows and these constants.
RECORDED_PGBOUNCER = "1.26.1"
RECORDED_POSTGRESQL = 17
RECORDED_PSYCOPG = ("3.3.11", 180007, "binary", "3.3.4")  # psycopg, libpq, impl, psycopg_pool


def recorded_versions_missing_from_the_record() -> list[str]:
    """The recorded versions the record's Setup tables do not state (libpq as `18.6`)."""
    from pathlib import Path

    from tests.support.proxysql import recorded_version

    setup = Path(__file__).resolve().parents[2] / "docs" / "proxy-measurements.md"
    rows = setup.read_text().split("## Setup", 1)[1].split("\n\n", 2)[1]
    proxysql = setup.read_text().split("## ProxySQL", 1)[1]
    psycopg_version, libpq, impl, pool_version = RECORDED_PSYCOPG
    stated = {
        "PgBouncer": f"| PgBouncer | {RECORDED_PGBOUNCER},",
        "PostgreSQL": f"| PostgreSQL | {RECORDED_POSTGRESQL} (",
        "psycopg": f"| psycopg | {psycopg_version} ({impl}), libpq {libpq // 10000}.{libpq % 100}; "
        f"psycopg_pool {pool_version} ",
    }
    missing = [name for name, text in stated.items() if text not in rows]
    return missing if f"| ProxySQL | {recorded_version()} (" in proxysql else [*missing, "ProxySQL"]


def dockerfile_pgbouncer_version() -> str:
    """The version `docker/pgbouncer/Dockerfile` builds (its `PGBOUNCER_VERSION` build arg)."""
    from pathlib import Path

    dockerfile = Path(__file__).resolve().parents[2] / "docker" / "pgbouncer" / "Dockerfile"
    line = next(
        line
        for line in dockerfile.read_text().splitlines()
        if line.startswith("ARG PGBOUNCER_VERSION=")
    )
    return line.split("=", 1)[1].strip()


def installed_psycopg() -> tuple[str, int, str, str]:
    """psycopg's version, the libpq version it uses (as `PQlibVersion`), its implementation and
    psycopg_pool's version (the pool's open timeout and log messages are psycopg_pool's)."""
    import psycopg_pool

    return psycopg.__version__, psycopg.pq.version(), psycopg.pq.__impl__, psycopg_pool.__version__


async def database_major_version() -> int:
    """The PostgreSQL major version behind the proxy (asked directly: `server_version_num`)."""
    return int(await _admin_scalar("SHOW server_version_num")) // 10000


async def _admin_scalar(sql: str) -> Any:
    return (await admin_query(sql))[0][0]


async def running_pgbouncer_version() -> str:
    """The version the proxy under test reports (`SHOW VERSION` on its admin console)."""
    rows = await admin_console("SHOW VERSION")
    return str(next(iter(rows[0].values()))).removeprefix("PgBouncer ").split()[0]


async def reset_proxy_settings() -> None:
    """Undo what an aborted earlier run may have left: the configured `max_prepared_statements`
    and no released server connection with state on it."""
    await admin_console(f"SET max_prepared_statements = {CONFIGURED_MAX_PREPARED}")
    await scrub()


@asynccontextmanager
async def _cancelled_on_exit(*tasks: asyncio.Future[Any]) -> AsyncGenerator[None]:
    """Never leave a scenario's tasks running (e.g. when a wait timed out)."""
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _active_pid(pattern: str) -> int | None:
    """A backend of the test database running a statement matching `pattern` (a unique marker)."""
    rows = await admin_query(
        "SELECT pid FROM pg_stat_activity WHERE query LIKE %s AND pid <> pg_backend_pid() "
        "AND state = 'active' AND datname = current_database()",
        (pattern,),
    )
    return rows[0][0] if rows else None


async def _runs_on(pid: int, pattern: str) -> bool:
    """Whether backend `pid` runs a statement matching `pattern` now (another session's statement
    of the same text does not count)."""
    rows = await admin_query(
        "SELECT 1 FROM pg_stat_activity WHERE pid = %s AND query LIKE %s AND state = 'active'",
        (pid, pattern),
    )
    return bool(rows)


async def _active_like(pattern: str) -> bool:
    return await _active_pid(pattern) is not None


async def _stops(pattern: str, *, within: float = 5.0) -> bool:
    async def gone() -> bool:
        return not await _active_like(pattern)

    return await raised_by(wait_until(gone, within=within)) is None


# --------------------------------------------------------------------------- session state
@dataclass(frozen=True)
class StateHandoff:
    """One client changes session state; who sees it afterwards.

    `owner_*`: the client that changed it (the driver), before and after another client held its
    server connection. `observer_*`: a plain client asking right after the owner released it.
    """

    owner_value: Any
    observer_shares_server: bool
    observer_value: Any
    holder_took_owner_server: bool
    owner_moved: bool
    owner_value_after: Any


async def state_handoff(
    probe_sql: str,
    *,
    setup_sql: str | None = None,
    case: TzCase | None = None,
    options: dict[str, Any] | None = None,
) -> StateHandoff:
    """The driver (one pooled client) sets state (its connection setup or `setup_sql`); then an
    observer reads `probe_sql`, a holder takes a server connection in a transaction and the driver
    reads `probe_sql` again."""
    extra: dict[str, Any] = {} if case is None else {"case": case}
    seen: list[int] = []
    try:
        async with (
            open_driver(options=options, pool=SINGLE, **extra) as driver,
            proxy_client() as observer,
            proxy_client() as holder,
        ):
            async with driver.connection() as conn:
                if setup_sql is not None:
                    await conn.execute(setup_sql, None)
                owner_pid, owner_value = (await conn.fetch_all(_pid_and(probe_sql), None))[0]
            seen.append(owner_pid)
            observer_pid, observer_value = (await _rows(observer, _pid_and(probe_sql)))[0]
            seen.append(observer_pid)
            async with holding_a_server(holder) as holder_pid, driver.connection() as conn:
                seen.append(holder_pid)
                after_pid, owner_after = (await conn.fetch_all(_pid_and(probe_sql), None))[0]
                seen.append(after_pid)
    finally:
        await scrub(seen)
    return StateHandoff(
        owner_value,
        observer_pid == owner_pid,
        observer_value,
        holder_pid == owner_pid,
        after_pid != owner_pid,
        owner_after,
    )


def _pid_and(probe_sql: str) -> str:
    return f"SELECT pg_backend_pid(), ({probe_sql})"


@dataclass(frozen=True)
class ParameterHandoff:
    """A raw client `SET`s a parameter and goes idle; an observer runs on the server connection it
    released; then the client asks again. A tracked parameter is the observer's own value and the
    client's again afterwards; an untracked one leaks to the observer."""

    observer_shares_server: bool
    observer_value: str
    owner_value_after: str
    owner_kept_server: bool
    """The client's later statement ran on the server connection its pid query after the `SET`
    ran on (the `SET` itself returns no pid)."""


async def parameter_handoff(name: str, set_sql: str) -> ParameterHandoff:
    """`set_sql` on one raw client, then `current_setting(name)` on an observer and on the client
    (the pid and the value in one statement each)."""
    probe = f"SELECT pg_backend_pid(), current_setting('{name}')"
    seen: list[int] = []
    try:
        async with proxy_client() as owner, proxy_client() as observer:
            await _execute(owner, set_sql)
            owner_pid = await _scalar(owner, "SELECT pg_backend_pid()")
            seen.append(owner_pid)
            observer_pid, observer_value = (await _rows(observer, probe))[0]
            seen.append(observer_pid)
            after_pid, owner_after = (await _rows(owner, probe))[0]
            seen.append(after_pid)
    finally:
        await scrub(seen)
    return ParameterHandoff(
        observer_pid == owner_pid, observer_value, owner_after, after_pid == owner_pid
    )


async def startup_options_refusal(options: str) -> str:
    """The last line of the connection error a client whose startup packet carries `options`
    gets (PgBouncer's refusal; `""` when it connected)."""
    error = await raised_by(_connect_with_options(options))
    return "" if error is None else str(error).strip().splitlines()[-1]


async def _connect_with_options(options: str) -> None:
    async with proxy_client(options=options) as client:
        await _execute(client, "SELECT 1")


def leave_a_released_server() -> None:
    """A raw client runs one statement through the proxy and closes: PgBouncer keeps the server
    connection it used for the next client (session mode resets it first). Synchronous."""
    params: dict[str, Any] = {**_proxy_params(), "autocommit": True, "prepare_threshold": None}
    with psycopg.connect(**params) as client:
        client.execute("SELECT 1")


def server_connections_to_test_database() -> int:
    """PgBouncer's server connections to the test database (`SHOW SERVERS`, synchronous)."""
    database = _database()
    with _sync_console() as console:
        cursor = console.execute("SHOW SERVERS")
        names = [column.name for column in cursor.description or []]
        rows = [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
    return sum(1 for row in rows if row["database"] == database)


# --------------------------------------------------------------------------- pins
@dataclass(frozen=True)
class PinSessions:
    """Server pids of two statements on one pin, with a holder in between."""

    first: int
    holder: int
    second: int

    @property
    def same_server(self) -> bool:
        return self.first == self.second

    @property
    def holder_took_pin_server(self) -> bool:
        return self.holder == self.first


async def pin_sessions(*, transactional: bool) -> PinSessions:
    """`pin()` (inside `begin()` when `transactional`): statement, holder, statement."""
    from asyncopation.connection import executor

    async with proxy_client() as holder, executor.pin(ALIAS) as pinned:
        if transactional:
            await pinned.begin()
        first = (await pinned.fetch_all("SELECT pg_backend_pid()", None))[0][0]
        async with holding_a_server(holder) as holder_pid:
            second = (await pinned.fetch_all("SELECT pg_backend_pid()", None))[0][0]
        if transactional:
            await pinned.rollback()
    return PinSessions(first, holder_pid, second)


# --------------------------------------------------------------------------- cancellation
@dataclass(frozen=True)
class CancelBeside:
    """The driver's statement is cancelled while another client's statement runs."""

    cancelled: bool
    statement_stopped: bool
    other_outcome: str


async def cancel_beside_another_client() -> CancelBeside:
    """Driver: `pg_sleep(30)`; another client: `pg_sleep(3)`; cancel the driver's task."""
    mine, theirs = _marker(), _marker()
    async with open_driver(pool=SINGLE) as driver, proxy_client() as other:

        async def worker() -> None:
            async with driver.connection() as conn:
                await conn.fetch_all(f"SELECT pg_sleep({SLEEP_SECONDS}) /* {mine} */", None)

        task = asyncio.create_task(worker())
        other_task = asyncio.create_task(_execute(other, f"SELECT pg_sleep(3) /* {theirs} */"))
        async with _cancelled_on_exit(task, other_task):
            await wait_until(lambda: _active_like(f"%{mine}%"))
            await wait_until(lambda: _active_like(f"%{theirs}%"))
            task.cancel()
            await asyncio.wait([task])
            stopped = await _stops(f"%{mine}%")
            other_error = await raised_by(other_task)
    return CancelBeside(task.cancelled(), stopped, outcome_name(other_error))


@dataclass(frozen=True)
class StaleCancel:
    """A client that is not running anything sends a cancel request.

    `victim_slept_fully`: the victim's statement slept its whole `VICTIM_SLEEP`, measured by the
    server's own clock inside the statement (a cancel that reached it would end it early, with an
    error, and an errored statement counts as not slept). The host clock is not used: it is not
    the clock `pg_sleep` runs on. With `victim_outcome == "ok"` it is true by construction; it
    checks that the statement really slept."""

    victim_shares_server: bool
    victim_outcome: str
    victim_slept_fully: bool


VICTIM_SLEEP = 5.0
# The time from the statement's start to after its pg_sleep, both on the server's clock; the
# MATERIALIZED CTE makes the sleep run before the outer target list reads clock_timestamp().
_TIMED_SLEEP_SQL = (
    "WITH slept AS MATERIALIZED (SELECT pg_sleep({seconds})) "
    "SELECT extract(epoch FROM clock_timestamp() - statement_timestamp())::float8 "
    "FROM slept /* {marker} */"
)


async def stale_cancel() -> StaleCancel:
    """Client A runs one statement and goes idle; B takes a server connection in a transaction
    and runs `pg_sleep(5)`; A sends `cancel_safe()` meanwhile. What happens to B's statement?"""
    marker = _marker()
    async with proxy_client() as sender, proxy_client() as victim:
        sender_pid = await _scalar(sender, "SELECT pg_backend_pid()")
        async with holding_a_server(victim) as victim_pid:
            sql = _TIMED_SLEEP_SQL.format(seconds=VICTIM_SLEEP, marker=marker)
            sleeping = asyncio.create_task(_scalar(victim, sql))
            async with _cancelled_on_exit(sleeping):
                await wait_until(lambda: _active_like(f"%{marker}%"))
                await sender.cancel_safe(timeout=5.0)
                error = await raised_by(sleeping)  # holding_a_server's ROLLBACK ends a failed one
            slept = sleeping.result() if error is None else 0.0
    return StaleCancel(victim_pid == sender_pid, outcome_name(error), slept >= VICTIM_SLEEP)


@dataclass(frozen=True)
class CancelInTransaction:
    """ADR-0003 Decision 7 through the proxy: a statement cancelled inside a transaction."""

    cancelled: bool
    connection_closed: bool
    statement_stopped: bool
    backend_ended: bool
    next_reuses_server: bool
    next_in_transaction: bool
    next_rows: list[tuple[Any, ...]]
    rows_left: int


async def cancel_in_transaction(table: str) -> CancelInTransaction:
    """Insert inside `begin()`, cancel while `pg_sleep(30)` runs; then the next borrower."""
    marker = _marker()
    held: dict[str, Any] = {}
    async with open_driver(pool=SINGLE) as driver:

        async def worker() -> None:
            async with driver.connection() as conn:
                held["raw"] = conn._raw
                await conn.begin()
                await conn.execute(f"INSERT INTO {table} (name) VALUES ('cancelled')", None)
                held["pid"] = await backend_pid(conn)  # inside the transaction: its server
                await conn.fetch_all(f"SELECT pg_sleep({SLEEP_SECONDS}) /* {marker} */", None)

        task = asyncio.create_task(worker())
        async with _cancelled_on_exit(task):
            await wait_until(lambda: _active_like(f"%{marker}%"))
            task.cancel()
            await asyncio.wait([task])
        stopped = await _stops(f"%{marker}%")
        ended = await backend_ends(held["pid"])
        async with driver.connection() as conn:
            rows = await conn.fetch_all("SELECT 1", None)
            next_pid = await backend_pid(conn)
            next_in_transaction = await in_transaction(conn)
    return CancelInTransaction(
        task.cancelled(),
        held["raw"].closed,
        stopped,
        ended,
        next_pid == held["pid"],
        next_in_transaction,
        rows,
        await scratch_count(table),
    )


@dataclass(frozen=True)
class DiscardAftermath:
    """The driver discards a client connection (its task was cancelled); what the backend does.

    The backend is the server pid the discarded client was using at that moment, read inside its
    transaction or - in autocommit - the one a session-pooled client owns."""

    cancelled: bool
    client_closed: bool
    backend_ended: bool
    next_gets_the_backend: bool
    rows_left: int | None
    next_cursors: int | None = None
    """Open cursors (`pg_cursors`) the next client sees on its server connection; only for the
    autocommit kinds, whose client left a held cursor and `SET` `PROBE_SETTING` before."""
    next_setting: str | None = None
    """`PROBE_SETTING` as the next client sees it (autocommit kinds only, like `next_cursors`)."""


DISCARD_KINDS = ("commit", "stream-in-transaction", "stream-in-autocommit", "cursor-close")
_AUTOCOMMIT_KINDS = ("stream-in-autocommit", "cursor-close")
_NEXT_CLIENT_SQL = (
    f"SELECT pg_backend_pid(), (SELECT count(*) FROM pg_cursors), "
    f"current_setting('{PROBE_SETTING}', true)"
)
_STREAM_SQL_100 = "SELECT g FROM generate_series(1, 100) g"


async def discard_aftermath(kind: str, *, table: str | None = None) -> DiscardAftermath:
    """Cancel a task of a single-connection driver at one point of `DISCARD_KINDS`:
    `commit` - while `COMMIT` runs a slow deferred trigger (`table` from `install_slow_commit`);
    `stream-in-transaction` / `stream-in-autocommit` - while it sits in an open stream;
    `cursor-close` - while an autocommit stream's cursor `CLOSE` is in flight (client side)."""
    if kind not in DISCARD_KINDS:
        raise ValueError(f"unknown discard kind {kind!r}; one of {DISCARD_KINDS}")
    from tests.support.drivers.scenarios import slow_cursor_close

    ready = asyncio.Event()
    held: dict[str, Any] = {}
    async with open_driver(pool=SINGLE) as driver:

        async def worker() -> None:
            async with driver.connection() as conn:
                held["raw"] = conn._raw
                if kind == "commit":
                    await conn.begin()
                    await conn.execute(f"INSERT INTO {table} (name) VALUES ('discarded')", None)
                    held["pid"] = await backend_pid(conn)
                    await conn.commit()
                    return
                if kind == "stream-in-transaction":
                    await conn.begin()
                else:  # state the next client must not see on this server connection
                    await conn.execute(f"SET {PROBE_SETTING} = 'discarded'", None)
                held["pid"] = await backend_pid(conn)
                async with conn.stream(_STREAM_SQL_100, None, 2) as rows:
                    await anext(rows)
                    if kind != "cursor-close":  # cursor-close: leaving the stream sleeps in CLOSE
                        ready.set()
                        await asyncio.Event().wait()

        async def commit_running() -> bool:
            pid = held.get("pid")
            return pid is not None and await _runs_on(pid, "COMMIT%")

        with slow_cursor_close(ready) if kind == "cursor-close" else nullcontext():
            task = asyncio.create_task(worker())
            async with _cancelled_on_exit(task):
                await wait_until(commit_running if kind == "commit" else _event_set(ready))
                task.cancel()
                await asyncio.wait([task])
        ended = await backend_ends(held["pid"])
        async with driver.connection() as conn:  # one statement: one server connection
            next_pid, cursors, setting = (await conn.fetch_all(_NEXT_CLIENT_SQL, None))[0]
    autocommit = kind in _AUTOCOMMIT_KINDS
    return DiscardAftermath(
        task.cancelled(),
        held["raw"].closed,
        ended,
        next_pid == held["pid"],
        await scratch_count(table) if table else None,
        cursors if autocommit else None,
        setting if autocommit else None,
    )


def _event_set(event: asyncio.Event) -> Callable[[], Awaitable[bool]]:
    async def probe() -> bool:
        return event.is_set()

    return probe


# --------------------------------------------------------------------------- backend loss
@dataclass(frozen=True)
class BackendLoss:
    """The server backend of an idle client is terminated; the client then opens a transaction.

    `terminated`: the backend really ended (so an unaffected client is a measurement, not a
    termination that silently failed). `error` / `next_error`: what the first statement and the
    one after it raised (the driver's `django.db` exceptions, ADR-0003). `message`: the first line
    of the first error's message (`""` without one). `is_disconnect` / `next_is_disconnect`: the
    driver classifies that error as a disconnect."""

    terminated: bool
    error: BaseException | None
    is_disconnect: bool
    connection_closed: bool
    next_error: BaseException | None
    message: str
    next_is_disconnect: bool


async def terminate_then_transaction() -> BackendLoss:
    """Driver client reads its pid (autocommit), the backend is terminated directly, then
    `begin()` + a statement, then one more statement on the same connection."""
    async with open_driver(pool=SINGLE) as driver, driver.connection() as conn:
        terminated = await terminate_backend(await backend_pid(conn))
        await conn.begin()
        error = await raised_by(conn.fetch_all("SELECT 1", None))
        closed = conn._raw.closed
        next_error = await raised_by(conn.fetch_all("SELECT 1", None))
        await conn.rollback()
        return BackendLoss(
            terminated,
            error,
            error is not None and driver.is_disconnect(error),
            closed,
            next_error,
            _first_line(error),
            next_error is not None and driver.is_disconnect(next_error),
        )


def _first_line(error: BaseException | None) -> str:
    return "" if error is None else next(iter(str(error).splitlines()), "")


@dataclass(frozen=True)
class LostInTransaction:
    """A pin's backend is terminated after its transaction ran a statement (the pid is read inside
    that transaction); then one more statement, or `commit()`. `error` / `message` /
    `is_disconnect`: what that call raised (first line of its message, the driver's
    classification); `client_closed`: the driver closed the pin's client connection (discarded
    it); `broken`: the pin after it; `rollback_error` / `exit_error`: the cleanup;
    `in_flight` / `pool_in_use` / `pool_waiting`: once the pool settled."""

    terminated: bool
    error: BaseException | None
    message: str
    is_disconnect: bool
    client_closed: bool
    broken: bool
    rollback_error: BaseException | None
    exit_error: BaseException | None
    in_flight: int
    pool_in_use: int
    pool_waiting: int


LOST_IN_TRANSACTION_CALLS = ("statement", "commit")


async def terminate_inside_a_transaction(then: str) -> LostInTransaction:
    """`pin()` + `begin()` + a statement that reads the pid (so the transaction runs on that
    server connection, in either pooling mode); the backend is terminated directly; then `then`
    (one of `LOST_IN_TRANSACTION_CALLS`), `rollback()` and the pin exit."""
    if then not in LOST_IN_TRANSACTION_CALLS:
        raise ValueError(f"unknown call {then!r}; one of {LOST_IN_TRANSACTION_CALLS}")
    from asyncopation.connection import executor, registry
    from asyncopation.connection.lifecycle import ensure_driver
    from tests.support.executors.live import settled_pool
    from tests.support.live_backend import client_is_open, pinned_client

    driver = await ensure_driver(ALIAS)
    seen: dict[str, Any] = {}

    async def block() -> None:
        async with executor.pin(ALIAS) as pinned:
            await pinned.begin()
            pid = (await pinned.fetch_all("SELECT pg_backend_pid()", None))[0][0]
            client = pinned_client(pinned)
            seen["terminated"] = await terminate_backend(pid)
            call = pinned.commit() if then == "commit" else pinned.fetch_all("SELECT 1", None)
            seen["error"] = await raised_by(call)
            seen["client_closed"] = not client_is_open(client)
            seen["broken"] = pinned.broken
            seen["rollback_error"] = await raised_by(pinned.rollback())

    exit_error = await raised_by(block())
    if "rollback_error" not in seen:  # the scenario itself failed before its cleanup
        raise RuntimeError("terminate_inside_a_transaction did not run through") from exit_error
    pool = await settled_pool()
    error = seen["error"]
    return LostInTransaction(
        seen["terminated"],
        error,
        _first_line(error),
        error is not None and driver.is_disconnect(error),
        seen["client_closed"],
        seen["broken"],
        seen["rollback_error"],
        exit_error,
        registry.in_flight(ALIAS),
        pool.in_use,
        pool.waiting,
    )


# --------------------------------------------------------------------------- prepared statements
@dataclass(frozen=True)
class PreparedHop:
    """A statement executed twice by the driver; another client's server connection between.

    `first` / `second`: the statement's outcome in each round (`"correct"`, `"wrong:<value>"`, an
    error class, or `"open:<error class>"` / `"-"` when the driver could not open); `follow_up`:
    a second statement of round 2 (prepared in round 1 too); `moved`: round 2 ran on another
    server connection (`None` when unknown)."""

    first: str
    second: str
    follow_up: str
    moved: bool | None
    open_collision: bool | None = None
    """When the driver could not open: psycopg_pool logged "prepared statement ... already
    exists" for its connections (`None` when it opened)."""


_SETUP_COLLISION = 'prepared statement "_pg3_0" already exists'
PREPARED_SQL = "SELECT %s::int + 0 AS value, pg_backend_pid() AS pid"
IMPOSTOR_SQL = "SELECT %s::int * 1000 AS value, pg_backend_pid() AS pid"
FOLLOW_UP_SQL = "SELECT 1 AS follow_up"


@asynccontextmanager
async def max_prepared_statements(value: int) -> AsyncGenerator[None]:
    """`SET max_prepared_statements` on the admin console for the scenario, then restore it."""
    await admin_console(f"SET max_prepared_statements = {value}")
    try:
        yield
    finally:
        await admin_console(f"SET max_prepared_statements = {CONFIGURED_MAX_PREPARED}")


async def prepared_after_hop(
    *, options: dict[str, Any], max_prepared: int, case: TzCase | None = None
) -> PreparedHop:
    """Round 1: the driver runs `PREPARED_SQL` and `FOLLOW_UP_SQL`; a holder takes that server
    connection; an impostor (`prepare_threshold=0`) runs `IMPOSTOR_SQL` elsewhere, preparing it
    under the same psycopg name (`_pg3_0`); round 2: the driver runs both statements again."""
    extra: dict[str, Any] = {} if case is None else {"case": case}
    seen: list[int] = []
    async with max_prepared_statements(max_prepared):
        try:
            return await _prepared_rounds(build_driver(options=options, pool=SINGLE, **extra), seen)
        finally:
            await scrub(seen)


async def _prepared_rounds(driver: Any, seen: list[int]) -> PreparedHop:
    async with AsyncExitStack() as stack:
        with _pool_log() as logged:
            open_error = await raised_by(driver.open())
        stack.push_async_callback(driver.close)
        if open_error is not None:
            collision = any(_SETUP_COLLISION in message for message in logged)
            name = f"open:{type(open_error).__name__}"
            return PreparedHop(name, "-", "-", None, open_collision=collision)
        holder = await stack.enter_async_context(proxy_client())
        impostor = await stack.enter_async_context(proxy_client(prepare_threshold=0))
        first, first_pid, _ = await _prepared_round(driver, 1)
        seen += [first_pid] if first_pid else []
        async with holding_a_server(holder) as holder_pid:
            seen.append(holder_pid)
            seen.append((await _rows(impostor, IMPOSTOR_SQL, (7,)))[0][1])
            second, second_pid, follow_up = await _prepared_round(driver, 2)
        seen += [second_pid] if second_pid else []
    moved = None if first_pid is None or second_pid is None else second_pid != first_pid
    return PreparedHop(first, second, follow_up, moved)


@contextmanager
def _pool_log() -> Generator[list[str]]:
    """The messages psycopg_pool logs (logger `psycopg.pool`) while the block runs."""
    import logging

    messages: list[str] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            messages.append(record.getMessage())

    logger = logging.getLogger("psycopg.pool")
    handler = _Collect(level=logging.DEBUG)
    logger.addHandler(handler)
    try:
        yield messages
    finally:
        logger.removeHandler(handler)


async def _prepared_round(driver: Any, value: int) -> tuple[str, int | None, str]:
    async with driver.connection() as conn:
        rows: list[Any] = []
        error = await raised_by(_fetch_into(conn, PREPARED_SQL, (value,), rows))
        follow: list[Any] = []
        follow_error = await raised_by(_fetch_into(conn, FOLLOW_UP_SQL, None, follow))
    values = [row[0] for row in rows]
    pid = rows[0][1] if rows else None
    return classify_rows(error, values, [value]), pid, classify_rows(follow_error, follow, [(1,)])


async def _fetch_into(conn: Any, sql: str, params: Any, into: list[Any]) -> None:
    into.extend(await conn.fetch_all(sql, params))


# --------------------------------------------------------------------------- server-side cursors
@dataclass(frozen=True)
class StreamHop:
    """A stream read in chunks while another client holds the server connection it started on.

    `rows`: `"correct"`, `"wrong:<rows>"` or the error class. `close`: what leaving the stream
    raised (`"ok"` also when the driver swallowed a failed autocommit `CLOSE`, see
    `still_tracked`). `moved`: the connection's next statement ran on another server (`None`
    when asking for its pid failed).
    `left_on_first_server`: the stream's cursors on the server connection it was declared on,
    counted by the holder in its transaction there after the stream was left (`None` when the
    holder did not get that server connection or the stream used no server cursor).
    `still_tracked`: the driver still tracks the cursor after leaving the stream (its CLOSE
    failed; the connection's release retries it). `impostor_cursor_left`: the impostor's cursors
    left on its server connection after the stream was left (`None` without an impostor)."""

    rows: str
    close: str
    moved: bool | None
    left_on_first_server: int | None = None
    still_tracked: bool = False
    impostor_cursor_left: int | None = None


STREAM_SQL = "SELECT 'mine' AS who, g FROM generate_series(1, 6) g"
EXPECTED_STREAM = [("mine", g) for g in range(1, 7)]
IMPOSTORS = (None, "same-name", "counter-only")
_CURSOR_COUNT_SQL = "SELECT pg_backend_pid(), count(*) FROM pg_cursors WHERE name = %s"


async def stream_after_hop(
    *, server_side_cursors: bool, transactional: bool, impostor: str | None = None
) -> StreamHop:
    """The driver opens a stream (chunks of 2) and reads the first chunk; a holder takes a server
    connection; an `impostor` (see `IMPOSTORS`) declares a held cursor on another server
    connection - with the stream's own name, or with the name the stream would have had from the
    per-process counter alone (another process); the driver reads the rest and leaves the stream;
    the holder and the impostor then look for the cursors on their server connections."""
    overrides = {"DISABLE_SERVER_SIDE_CURSORS": not server_side_cursors}
    seen: list[int] = []
    rows: list[Any] = []
    try:
        async with AsyncExitStack() as stack:
            driver = await stack.enter_async_context(open_driver(pool=SINGLE, overrides=overrides))
            holder = await stack.enter_async_context(proxy_client())
            other = await stack.enter_async_context(proxy_client())
            conn = await stack.enter_async_context(driver.connection())
            if transactional:
                await conn.begin()
            first_pid = await backend_pid(conn)
            seen.append(first_pid)
            stream = conn.stream(STREAM_SQL, None, 2)
            chunks = await stream.__aenter__()
            rows += await anext(chunks)
            cursor = conn._open_cursors[0] if conn._open_cursors else None
            name = getattr(cursor, "name", None)
            async with holding_a_server(holder) as holder_pid:
                seen.append(holder_pid)
                declared = await _declare_impostor(other, name, impostor)
                seen += [declared[0]] if declared else []
                error = await raised_by(_drain_into(chunks, rows))
                close_error = await raised_by(stream.__aexit__(None, None, None))
                second_pid = await pid_or_error(conn)
                left = await _cursors_on(holder, name, expected_pid=first_pid)
                still_tracked = cursor is not None and cursor in conn._open_cursors
                impostor_left = await _cursors_on(
                    other, *declared[1:], expected_pid=declared[0] if declared else None
                )
            seen += [second_pid] if isinstance(second_pid, int) else []
            if transactional:
                await raised_by(conn.rollback())
    finally:
        await scrub(seen)
    moved = second_pid != first_pid if isinstance(second_pid, int) else None
    return StreamHop(
        classify_rows(error, rows, EXPECTED_STREAM),
        outcome_name(close_error),
        moved,
        left,
        still_tracked,
        impostor_left if impostor is not None else None,
    )


async def _cursors_on(
    client: psycopg.AsyncConnection, name: str | None = None, *, expected_pid: int | None = None
) -> int | None:
    """Cursors named `name` in the session of the server connection `client` gets now, when that
    is the `expected_pid` one (`None` otherwise, or without a name)."""
    if name is None or expected_pid is None:
        return None
    pid, count = (await _rows(client, _CURSOR_COUNT_SQL, (name,)))[0]
    return count if pid == expected_pid else None


async def _declare_impostor(
    other: psycopg.AsyncConnection, name: str | None, impostor: str | None
) -> list[Any]:
    """`[pid, name]` of the impostor's held cursor (`[]` without one)."""
    if impostor is None or name is None:
        return []
    if impostor == "counter-only":  # the name before issue #89: `_asyncopation_curs_<n>`
        name = f"_asyncopation_curs_{name.rsplit('_', 1)[1]}"
    await _execute(
        other,
        f'DECLARE "{name}" NO SCROLL CURSOR WITH HOLD FOR '
        "SELECT 'theirs' AS who, g FROM generate_series(101, 106) g",
    )
    return [await _scalar(other, "SELECT pg_backend_pid()"), name]


async def _drain_into(chunks: Any, into: list[Any]) -> None:
    async for chunk in chunks:
        into.extend(chunk)


async def pid_or_error(conn: Any) -> int | BaseException:
    """The connection's server pid, or what asking for it raised."""
    try:
        return await backend_pid(conn)
    except Exception as exc:
        return exc


# --------------------------------------------------------------------------- pools (#8)
POOL_COUNTERS = ("cl_active", "cl_waiting", "sv_active", "sv_idle", "sv_used")
MAPPING_DATABASE = f"asyncopation_pool_{RUN_ID}"  # a pool (database, user) only this run uses


@dataclass(frozen=True)
class PoolMapping:
    """PgBouncer `SHOW POOLS` counters for the measurement database, as deltas from before the
    driver opened: with its client connections idle, and while `busy` of them hold a transaction
    that ran a statement."""

    idle: dict[str, int]
    busy: dict[str, int]


async def pool_mapping(*, clients: int, busy: int) -> PoolMapping:
    await admin_query(f"CREATE DATABASE {MAPPING_DATABASE}")
    try:
        return await _pool_mapping(clients, busy)
    finally:
        await admin_query(f"DROP DATABASE IF EXISTS {MAPPING_DATABASE} WITH (FORCE)")


async def _pool_mapping(clients: int, busy: int) -> PoolMapping:
    before = await _pool_counters()
    pool = {"min_size": clients, "max_size": clients, "timeout": 10}
    release = asyncio.Event()
    started: list[int] = []
    async with open_driver(pool=pool, overrides={"NAME": MAPPING_DATABASE}) as driver:
        await wait_until(lambda: _settled(driver, clients))
        idle = pool_delta(await _pool_counters(), before)

        async def holder() -> None:
            async with driver.connection() as conn:
                await conn.begin()
                await conn.fetch_all("SELECT 1", None)
                started.append(1)
                await release.wait()
                await conn.rollback()

        holders = [asyncio.create_task(holder()) for _ in range(busy)]
        async with _cancelled_on_exit(*holders):
            await wait_until(lambda: _count_is(started, busy))
            during = pool_delta(await _pool_counters(), before)
            release.set()
            await asyncio.gather(*holders)
    return PoolMapping(idle, during)


async def _settled(driver: Any, clients: int) -> bool:
    return driver.pool_stats().idle == clients


async def _count_is(items: list[Any], count: int) -> bool:
    return len(items) == count


async def _pool_counters() -> dict[str, int]:
    pools = await admin_console("SHOW POOLS")
    return pool_counters_of(pools, MAPPING_DATABASE, connections[ALIAS].settings_dict["USER"])


def pool_counters_of(pools: list[dict[str, Any]], database: str, user: str) -> dict[str, int]:
    """The `POOL_COUNTERS` of one (database, user) pool in `SHOW POOLS` rows; zeros without it."""
    match = [p for p in pools if p["database"] == database and p["user"] == user]
    return {name: int(match[0][name]) if match else 0 for name in POOL_COUNTERS}


def pool_delta(after: dict[str, int], before: dict[str, int]) -> dict[str, int]:
    return {name: after[name] - before[name] for name in POOL_COUNTERS}


async def clients_left_after_close() -> tuple[int, int]:
    """PgBouncer client connections tagged with a fresh `application_name`: while a driver with 3
    client connections is open, and once it closed (PgBouncer's view of a client-side leak)."""
    name = f"asyncopation_proxy_{uuid.uuid4().hex[:12]}"
    pool = {"min_size": 3, "max_size": 3, "timeout": 10}
    async with open_driver(options={"application_name": name}, pool=pool) as driver:
        await wait_until(lambda: _settled(driver, 3))
        open_count = await clients_named(name)
    return open_count, await clients_named_after_settling(name)


async def server_sessions_tagged_while_open(clients: int = 2) -> int:
    """Server sessions (`pg_stat_activity`, asked directly) carrying the `application_name` of a
    driver with `clients` idle client connections, while it is open: whether a test's tag, which
    the suite's session counts rely on, reaches the server through the proxy."""
    from tests.support.lifecycle.postgres import server_connections

    name = f"asyncopation_proxy_{uuid.uuid4().hex[:12]}"
    pool = {"min_size": clients, "max_size": clients, "timeout": 10}
    async with open_driver(options={"application_name": name}, pool=pool) as driver:
        await wait_until(lambda: _settled(driver, clients))
        return await server_connections(name)


async def clients_named_after_settling(name: str) -> int:
    """PgBouncer client connections whose `application_name` is `name`, once closed ones are gone
    (polled, bounded; returns the count left at the bound)."""

    async def none_left() -> bool:
        return await clients_named(name) == 0

    await raised_by(wait_until(none_left, within=5.0))
    return await clients_named(name)


async def clients_named(name: str) -> int:
    """PgBouncer client connections whose `application_name` is `name` (`SHOW CLIENTS`)."""
    clients = await admin_console("SHOW CLIENTS")
    return sum(1 for c in clients if c.get("application_name") == name)


# A parametrized test that every database runs: a skipped test before it would count as run.
SECOND_RUN_TEST = (
    "tests/integration/test_harness_selfcheck.py::test_seed_creates_expected_row_counts"
)


def second_run_outcome() -> tuple[int, str]:
    """Start a second pytest run through the same proxy while this run holds the lock: its exit
    code and output (it should stop before its first test). It inherits this run's environment,
    including the settings module pytest-django exported, so it would use the same database."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    done = subprocess.run(
        [sys.executable, "-m", "pytest", SECOND_RUN_TEST, "-q", "-p", "no:cacheprovider"],
        cwd=Path(__file__).resolve().parents[2],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=90,
    )
    return done.returncode, done.stdout + done.stderr

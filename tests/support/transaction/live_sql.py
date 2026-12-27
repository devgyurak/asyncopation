"""Live-database vocabulary of the async_atomic integration tests: a vendor-neutral scratch table,
backend-specific probe SQL, raw writes through the current executor, pool snapshots and the
transaction statements seen by an observer or by Django's query log.

The scratch table is created, read and dropped through Django's sync connection in a worker thread
(``in_sync``), so it works on every backend without a driver of our own. Its name carries a per-run
suffix: concurrent checkouts share the test database.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from typing import Any

from django.db import connections

from harness.settings import VENDOR
from tests.support.aio import gather_or_stop_all, wait_until
from tests.support.bare_select import SELECT_1
from tests.support.live_backend import IN_TRANSACTION_SQL
from tests.support.mysql_env import SERVER_THREAD_SQL
from tests.support.oracle_admin import SESSION_OF_ORACLE
from tests.support.oracle_sleep import SLEEP_FUNCTION
from tests.support.seeded import in_sync

ALIAS = "default"
TABLE = f"asyncopation_tx_{uuid.uuid4().hex[:8]}"

_SLEEP = {
    "postgresql": "SELECT pg_sleep(%s)",
    "mysql": "SELECT SLEEP(%s)",
    "mariadb": "SELECT SLEEP(%s)",
    "oracle": f"SELECT {SLEEP_FUNCTION}(%s) FROM DUAL",
}
_BACKEND_PID = {
    "postgresql": "SELECT pg_backend_pid()",
    "mysql": SERVER_THREAD_SQL,
    "mariadb": SERVER_THREAD_SQL,
    "oracle": f"SELECT {SESSION_OF_ORACLE} FROM DUAL",
}
SLEEP_SQL = _SLEEP[VENDOR]
BACKEND_PID_SQL = _BACKEND_PID[VENDOR]


# --------------------------------------------------------------------------- scratch table
def _run_sync(sql: str, params: Any = None) -> list[tuple[Any, ...]]:
    with connections[ALIAS].cursor() as cursor:
        cursor.execute(sql, params)
        if cursor.description is None:
            return []
        return [tuple(row) for row in cursor.fetchall()]


async def sync_sql(sql: str, params: Any = None) -> list[tuple[Any, ...]]:
    """One statement on Django's sync connection (autocommit) in a worker thread."""
    return await in_sync(partial(_run_sync, sql, params))


# Oracle has IF EXISTS from version 23 on. ORA-00942: there is no such table.
_DROP_ON_ORACLE = f"""BEGIN EXECUTE IMMEDIATE 'DROP TABLE {TABLE}';
EXCEPTION WHEN OTHERS THEN IF SQLCODE != -942 THEN RAISE; END IF; END;
/"""  # Django's cursor takes the last character off, a semicolon or a slash


def _drop() -> None:
    if VENDOR == "oracle":  # a cancelled statement holds its locks until the server ends it
        _run_sync("ALTER SESSION SET DDL_LOCK_TIMEOUT = 15")
        _run_sync(_DROP_ON_ORACLE)
        return
    _run_sync(f"DROP TABLE IF EXISTS {TABLE}")


async def create_table() -> str:
    await in_sync(_drop)
    await sync_sql(f"CREATE TABLE {TABLE} (name varchar(64) PRIMARY KEY)")
    return TABLE


async def drop_table() -> None:
    await in_sync(_drop)


async def clear_table(table: str = TABLE) -> None:
    await sync_sql(f"DELETE FROM {table}")


async def committed_names(table: str = TABLE) -> list[str]:
    """What another session sees: the committed names, sorted."""
    return [row[0] for row in await sync_sql(f"SELECT name FROM {table} ORDER BY name")]


def insert_sql(table: str = TABLE) -> str:
    return f"INSERT INTO {table} (name) VALUES (%s)"


def select_sql(table: str = TABLE) -> str:
    return f"SELECT name FROM {table} ORDER BY name"


# --------------------------------------------------------------------------- the current executor
def current() -> Any:
    """The executor the current task would use for ``default`` (pinned inside a block)."""
    from asyncopation.connection.executor import current_executor

    return current_executor(ALIAS)


async def insert(name: str, table: str = TABLE) -> None:
    """A raw-SQL write through the current executor (no write API before #20)."""
    await current().execute(insert_sql(table), (name,))


async def visible_names(table: str = TABLE) -> list[str]:
    """The names the current executor sees (its own uncommitted writes included)."""
    return [row[0] for row in await current().fetch_all(select_sql(table), None)]


async def backend_pid() -> int:
    return (await current().fetch_all(BACKEND_PID_SQL, None))[0][0]


async def in_transaction() -> bool:
    """Whether the current executor's session is inside a transaction (one statement first, so a
    session in autocommit answers False)."""
    await current().fetch_all(SELECT_1, None)
    return bool((await current().fetch_all(IN_TRANSACTION_SQL, None))[0][0])


# Long enough that a cancellation (or a 0.3 s timeout) lands while the statement runs. psycopg
# cancels it on the server; asyncmy does not (ADR-0003 Decision 7), so on MySQL / MariaDB the
# server runs it to its end inside the block's transaction, holding the scratch table's metadata
# lock that the teardown's DROP TABLE waits for: keep it short there.
CANCELLED_SLEEP_SECONDS = 30 if VENDOR == "postgresql" else 2


async def sleep_statement(seconds: float = CANCELLED_SLEEP_SECONDS) -> None:
    await current().fetch_all(SLEEP_SQL, (seconds,))


async def warm_up() -> None:
    """Open the driver (lazily, by one borrowed statement) so that pool statistics exist."""
    from asyncopation.connection.executor import BorrowedExecutor

    rows = await BorrowedExecutor(ALIAS).fetch_all(SELECT_1, None)
    assert rows == [(1,)], rows  # a desynced connection would hand back a stale reply


# --------------------------------------------------------------------------- pool snapshots
@dataclass(frozen=True)
class PoolSnapshot:
    """Pool counters of ``default`` on this loop plus the registry's in-flight units."""

    in_use: int
    idle: int
    waiting: int
    in_flight: int


def pool_snapshot() -> PoolSnapshot:
    from asyncopation.connection import registry

    stats = registry.pool_stats(ALIAS)
    return PoolSnapshot(stats.in_use, stats.idle, stats.waiting, registry.in_flight(ALIAS))


async def settled_snapshot(
    baseline: PoolSnapshot | None = None, within: float = 5.0
) -> PoolSnapshot:
    """The snapshot once nothing is in use, waiting or in flight (and, given a baseline, once the
    pool has replaced discarded connections up to the baseline's idle count). Returns the current
    snapshot when that does not happen within ``within`` seconds.

    psycopg's pool replaces a discarded connection in the background; asyncmy's pool only on the
    next acquire (ADR-0001 Decision 8, ADR-0003 Decision 7). So on MySQL / MariaDB, given a
    baseline, one statement is borrowed once nothing is in use and the snapshot is taken after it:
    a connection still in use or in flight shows the same as on PostgreSQL. On MySQL / MariaDB the
    snapshot therefore cannot tell a kept connection from a discarded one (the borrow replaces it);
    `tests/integration/mysql/test_transactions.py` checks keep and discard there."""
    refills_in_background = VENDOR == "postgresql"
    wanted_idle = 0 if baseline is None or not refills_in_background else baseline.idle

    async def settled() -> bool:
        snap = pool_snapshot()
        return (snap.in_use, snap.waiting, snap.in_flight) == (0, 0, 0) and snap.idle >= wanted_idle

    with suppress(TimeoutError):
        await wait_until(settled, within=within)
    if baseline is not None and not refills_in_background and settled_now():
        await warm_up()  # asyncmy reopens up to its minimum on this acquire
        with suppress(TimeoutError):
            await wait_until(settled, within=within)
    return pool_snapshot()


def settled_now() -> bool:
    snap = pool_snapshot()
    return (snap.in_use, snap.waiting, snap.in_flight) == (0, 0, 0)


async def baseline_snapshot() -> PoolSnapshot:
    """Warm the driver up and return the settled snapshot every scenario must return to."""
    await warm_up()
    return await settled_snapshot()


# --------------------------------------------------------------------------- transaction statements
_CONTROL_PREFIXES = (
    "BEGIN",
    "COMMIT",
    "ROLLBACK",
    "SAVEPOINT",
    "RELEASE SAVEPOINT",
)
_SID = re.compile(r"\bs\d*_x\d+\b", re.IGNORECASE)  # Oracle's are in upper case
_FAKED = re.compile(
    r"^-- (.*) \(faked\)$"
)  # what Django logs for a release on Oracle, which has none


def normalized_controls(sqls: Iterable[str]) -> list[str]:
    """The transaction-control statements among ``sqls``, unquoted, with savepoint ids replaced by
    ``sp1``, ``sp2``... in order of first appearance (Django's ids are ``s<thread>_x<n>``, ours
    ``s_x<n>``)."""
    names: dict[str, str] = {}

    def rename(match: re.Match[str]) -> str:
        return names.setdefault(match.group(0), f"sp{len(names) + 1}")

    controls = []
    for sql in sqls:
        plain = _FAKED.sub(r"\1", sql.strip()).replace('"', "").replace("`", "")
        if plain.upper().startswith(_CONTROL_PREFIXES):
            controls.append(_SID.sub(rename, plain))
    return controls


def observed_controls(recorder: Any) -> list[str]:
    """The normalized control statements an ADR-0005 recorder saw start (BEGIN / COMMIT / ROLLBACK
    are ``transaction`` events, savepoint statements ``query`` events)."""
    return normalized_controls(event.sql for event in recorder.started)


def django_controls(captured: Iterable[dict[str, Any]]) -> list[str]:
    """The normalized control statements of Django's query log (``CaptureQueriesContext``)."""
    return normalized_controls(query["sql"] for query in captured)


# --------------------------------------------------------------------------- small helpers
class ScenarioError(Exception):
    """The error a scenario raises on purpose inside a block."""


def error_name(exc: BaseException | None) -> str | None:
    return None if exc is None else type(exc).__name__


def error_class(exc: BaseException) -> str:
    """The name of its class. One of the driver's own has the driver's name in front: Django lets some out."""
    root = type(exc).__module__.partition(".")[0]
    name = type(exc).__name__
    return f"{root}.{name}" if root in ("oracledb", "psycopg", "asyncmy", "MySQLdb") else name


def cause_of(exc: BaseException | None) -> BaseException | None:
    """``exc.__cause__`` (``None`` for no exception)."""
    return None if exc is None else exc.__cause__


async def first_of(event: asyncio.Event, task: asyncio.Task[Any], within: float = 10.0) -> bool:
    """Wait until ``event`` is set or ``task`` is done (whichever comes first); True when the
    event was set. A task that fails early (e.g. an unsupported backend) ends the wait."""
    waiter = asyncio.ensure_future(event.wait())
    try:
        await asyncio.wait({waiter, task}, timeout=within, return_when=asyncio.FIRST_COMPLETED)
    finally:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
    return event.is_set()


@dataclass(frozen=True)
class OverlappingBlocks:
    """A second block started while the first holds its connection."""

    second_waited: bool  # the second block was seen waiting for a connection (it overlapped)
    same_connection: bool  # it got the first block's connection


async def overlapping_blocks(within: float = 2.0) -> OverlappingBlocks:
    """Two ``async_atomic`` blocks on ``default`` in two tasks, the second started while the first
    holds its connection: on a pool of one connection the second waits until the first ends and
    gets the same connection; on a larger pool it gets another one (it may be seen waiting while
    that one opens, so ``same_connection`` is what tells the two apart)."""
    from asyncopation import async_atomic

    entered, release = asyncio.Event(), asyncio.Event()

    async def first() -> int:
        async with async_atomic():
            pid = await backend_pid()
            entered.set()
            await release.wait()
            return pid

    async def second() -> int:
        async with async_atomic():
            return await backend_pid()

    holder = asyncio.create_task(first())
    await first_of(entered, holder)
    follower = asyncio.create_task(second())

    async def follower_waits() -> bool:
        return pool_snapshot().waiting == 1

    waited = False
    try:
        await wait_until(follower_waits, within=within)
        waited = True
    except TimeoutError:
        pass
    finally:
        release.set()
    first_pid, second_pid = await gather_or_stop_all([holder, follower], within=10.0)
    return OverlappingBlocks(waited, first_pid == second_pid)


def single_pool_settings(timeout: float = 5) -> dict[str, Any]:
    """Settings overrides for a pool of exactly one connection on `default`: psycopg reads its pool
    from `OPTIONS["pool"]`, the asyncmy driver from `ASYNCOPATION["pool"]` (Django's MySQL backend
    forwards every `OPTIONS` key to `MySQLdb.connect`, ADR-0001 Decision 8)."""
    pool = {"min_size": 1, "max_size": 1, "timeout": timeout}
    settings = connections.settings["default"]
    if VENDOR == "postgresql":
        return {"OPTIONS": {**settings.get("OPTIONS", {}), "pool": pool}}
    return {"ASYNCOPATION": {**settings.get("ASYNCOPATION", {}), "pool": pool}}

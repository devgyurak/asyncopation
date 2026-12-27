"""Interceptors on a real connection of the configured backend (the `spy` fixture; PostgreSQL,
MySQL and MariaDB since #7b): rewritten and annotated SQL, suppressed statements, and a pinned
transaction whose interceptor is cancelled.

Every function only *observes* and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any

from harness.settings import VENDOR
from tests.support.aio import wait_while_running
from tests.support.bare_select import SELECT_1
from tests.support.executors.ops import raised_by
from tests.support.executors.scenarios import executor_module
from tests.support.hooks.events import Recorder, hooks
from tests.support.hooks.interceptors import Prefixing, Rewriting, Suppressing, Waiting
from tests.support.hooks.scenarios import Observed, outcome_of
from tests.support.hooks.transactions import Seen
from tests.support.live_backend import (
    CURRENT_QUERY_SQL,
    INT_SQL,
    IS_ORACLE,
    TEN_TIMES_INT_SQL,
    in_open_transaction,
    new_marker,
)
from tests.support.oracle_admin import text_on_the_server

ALIAS = "default"
ANNOTATION = "/* asyncopation-interceptor */ "
MISSING_TABLE = "SELECT * FROM asyncopation_no_such_table"
SUPPLIED = [(42,), (43,)]


@asynccontextmanager
async def _executor(pinned: bool) -> Any:
    module = executor_module()
    if pinned:
        async with module.pin(ALIAS) as executor:
            yield executor
    else:
        yield module.BorrowedExecutor(ALIAS)


async def _intercepted(interceptor: Any, sql: str, params: Any, *, pinned: bool) -> Observed:
    recorder = Recorder()

    async def run() -> Any:
        async with _executor(pinned) as executor:
            return await executor.fetch_all(sql, params)

    with hooks().observe(recorder), hooks().intercept(interceptor):
        result, error = await outcome_of(run())
    return Observed(recorder, result, error)


async def annotated_real_fetch(*, pinned: bool) -> tuple[str, Observed]:
    """A statement that asks for its own text, and its outcome under an interceptor that prepends
    a SQL comment: the server reports the text it really ran. On Oracle a session may not read that,
    so there the administrator does, by a marker that no other statement has."""
    if not IS_ORACLE:
        sql = CURRENT_QUERY_SQL
        return sql, await _intercepted(Prefixing(ANNOTATION), sql, None, pinned=pinned)
    marker = new_marker()
    sql = f"SELECT '{marker}' FROM DUAL"
    observed = await _intercepted(Prefixing(ANNOTATION), sql, None, pinned=pinned)
    return sql, replace(observed, result=[(await text_on_the_server(marker),)])


async def rewritten_real_fetch(*, pinned: bool) -> Observed:
    """`SELECT <int %s>` with `(1,)`, rewritten to other SQL and parameters by an interceptor."""
    rewriting = Rewriting(TEN_TIMES_INT_SQL, (2,))
    return await _intercepted(rewriting, INT_SQL, (1,), pinned=pinned)


async def suppressed_real_fetch(*, pinned: bool) -> Observed:
    """A query on a table that does not exist, suppressed by an interceptor (the server would
    raise if it ever received it)."""
    return await _intercepted(Suppressing(list(SUPPLIED)), MISSING_TABLE, None, pinned=pinned)


@dataclass(frozen=True)
class SuppressedInTransaction:
    result: Any
    error: BaseException | None
    still_in_transaction: bool
    """A failed statement would have aborted the PostgreSQL transaction (MySQL / MariaDB keep a
    transaction open after a failed statement, so there it only shows nothing ended it)."""


async def suppressed_in_real_transaction() -> SuppressedInTransaction:
    """In a real pinned transaction: a statement, a suppressed query on a missing table, then a
    check that the transaction is still usable; rolled back at the end."""
    async with executor_module().pin(ALIAS) as executor:
        await executor.begin()
        await executor.fetch_all(SELECT_1, None)
        with hooks().intercept(Suppressing(list(SUPPLIED))):
            result, error = await outcome_of(executor.fetch_all(MISSING_TABLE, None))
        usable = await in_open_transaction(executor)
        await executor.rollback()
    return SuppressedInTransaction(result, error, usable)


@dataclass(frozen=True)
class CancelledInTransaction:
    error: BaseException | None
    broken: bool
    still_in_transaction: bool
    rollback_error: BaseException | None
    work_left_after_rollback: bool
    """Whether the work the transaction did is still there after the rollback (False: the
    rollback really undid it)."""


# The work a transaction does, and the check that a rollback undid it. PostgreSQL rolls back a
# `CREATE TEMPORARY TABLE`. MySQL / MariaDB do not (the table stays until the session ends), so
# there, and on Oracle, the table exists before BEGIN and the transaction inserts a row into it.
_CREATE, _DROP = {
    "mysql": ("CREATE TEMPORARY TABLE {} (id int)", "DROP TEMPORARY TABLE {}"),
    "mariadb": ("CREATE TEMPORARY TABLE {} (id int)", "DROP TEMPORARY TABLE {}"),
    "oracle": (
        "CREATE PRIVATE TEMPORARY TABLE ora$ptt_{} (id int) ON COMMIT PRESERVE DEFINITION",
        "DROP TABLE ora$ptt_{}",
    ),
}.get(VENDOR, ("", ""))
_NAME = "ora$ptt_{}" if IS_ORACLE else "{}"


async def _before_begin(executor: Any, table: str) -> None:
    if _CREATE:
        await executor.execute(_CREATE.format(table), None)


async def _transaction_work(executor: Any, table: str) -> None:
    if _CREATE:
        await executor.execute(f"INSERT INTO {_NAME.format(table)} (id) VALUES (1)", None)
    else:
        await executor.execute(f"CREATE TEMPORARY TABLE {table} (id int)", None)


async def _work_left(executor: Any, table: str) -> bool:
    if _CREATE:
        rows = await executor.fetch_all(f"SELECT COUNT(*) FROM {_NAME.format(table)}", None)
        await executor.execute(_DROP.format(table), None)
        return rows[0][0] > 0
    rows = await executor.fetch_all("SELECT to_regclass(%s)::text", (f"pg_temp.{table}",))
    return rows[0][0] is not None


async def cancel_interceptor_in_real_transaction(*, after: bool) -> CancelledInTransaction:
    """In a real pinned transaction that did some work, a `fetch_all` whose interceptor waits
    (before calling `execute`, or after it returned) is really cancelled; the worker then checks
    the transaction, rolls back and looks for the work."""
    table = f"asyncopation_icpt_{uuid.uuid4().hex[:12]}"
    interceptor = Waiting(after=after)
    seen = Seen()

    async def worker() -> None:
        async with executor_module().pin(ALIAS) as executor:
            await _before_begin(executor, table)
            await executor.begin()
            await _transaction_work(executor, table)
            with hooks().intercept(interceptor):
                seen["error"] = await raised_by(executor.fetch_all(SELECT_1, None))
            seen["broken"] = executor.broken
            seen["usable"] = await in_open_transaction(executor, changed=True)
            seen["rollback_error"] = await raised_by(executor.rollback())
            seen["left"] = await _work_left(executor, table)

    task = seen.task = asyncio.create_task(worker())

    async def entered() -> bool:
        return interceptor.entered.is_set()

    # Bounded (a regression that never reaches the interceptor fails in 5 s, not 120 s), and a
    # worker that fails before it is raised as itself.
    try:
        await wait_while_running(task, entered, within=5.0)
    finally:
        task.cancel()
        await asyncio.wait([task])
    return CancelledInTransaction(
        seen["error"], seen["broken"], seen["usable"], seen["rollback_error"], seen["left"]
    )

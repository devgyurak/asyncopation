"""Cancellation of ``async_atomic`` blocks on a live database (ADR-0011 Decision 11): a statement
cancelled mid-flight, a cancellation between statements, a second one during the exit ROLLBACK,
cancellations during BEGIN, during SAVEPOINT on entry, during COMMIT and during a commit hook.
After each the pool statistics must be back at their baseline.

The moment of a cancellation is fixed by a one-shot *gate* on the driver's call, never by a clock:
the gate signals, cancels its own task and then makes the real call, so the cancellation is
delivered at the call's first suspension - while the statement is on the wire, whatever the server
answers; a *holding* gate (for psycopg's BEGIN, which does no I/O) cancels its task and waits for
the cancellation itself. On PostgreSQL the gates patch psycopg / the psycopg driver; on MySQL /
MariaDB they patch the asyncmy driver's ``MySQLConnection`` at its own entry points, as the psycopg
gates do for that driver: its ``begin()`` sends BEGIN and its savepoints go through ``execute()``
(#7, PR #70). Which statement the cancellation hit is read from the observer's ``query_finished``
events whose error is the ``CancelledError``.

Every function only *observes* and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Coroutine, Generator
from dataclasses import dataclass
from functools import partial
from typing import Any

from harness.settings import VENDOR
from tests.support.hooks.events import Recorder
from tests.support.transaction.live_sql import (
    SLEEP_SQL,
    PoolSnapshot,
    baseline_snapshot,
    committed_names,
    first_of,
    insert,
    normalized_controls,
    observed_controls,
    settled_snapshot,
    sleep_statement,
)


# --------------------------------------------------------------------------- gates
@dataclass
class Gate:
    reached: asyncio.Event
    hold: bool
    fired: bool = False


@contextlib.contextmanager
def gated(
    target: Any, attribute: str, predicate: Callable[..., bool], *, hold: bool
) -> Generator[Gate]:
    """Patch the coroutine function ``target.attribute`` so that its first call matching
    ``predicate`` sets ``gate.reached`` and cancels the calling task, then makes the real call
    (or, when ``hold``, waits for the cancellation instead). Restored afterwards."""
    original = getattr(target, attribute)
    own = attribute in vars(target)
    gate = Gate(asyncio.Event(), hold)

    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        if not gate.fired and predicate(*args, **kwargs):
            gate.fired = True
            gate.reached.set()
            task = asyncio.current_task()
            assert task is not None
            task.cancel()  # delivered at the first suspension below
            if gate.hold:
                await asyncio.Event().wait()
        return await original(*args, **kwargs)

    setattr(target, attribute, wrapper)
    try:
        yield gate
    finally:
        if own:
            setattr(target, attribute, original)
        else:
            delattr(target, attribute)


def _psycopg_connection() -> Any:
    import psycopg

    return psycopg.AsyncConnection


def _driver_module() -> Any:
    from asyncopation.drivers.postgresql import connection

    return connection


def _in_transaction(connection: Any, *args: Any) -> bool:
    return not connection.autocommit


def _leaving_autocommit(connection: Any, value: bool) -> bool:
    return value is False


def _sql_starts_with(prefix: str) -> Callable[..., bool]:
    def matches(cursor: Any, sql: Any, *args: Any) -> bool:
        return str(sql).startswith(prefix)

    return matches


def _mysql_connection() -> Any:
    from asyncopation.drivers.mysql.connection import MySQLConnection

    return MySQLConnection


def _in_mysql_transaction(connection: Any, *args: Any) -> bool:
    return connection._in_transaction


def _oracle_connection() -> Any:
    from asyncopation.drivers.oracle.connection import OracleConnection

    return OracleConnection


def _in_oracle_transaction(connection: Any, *args: Any) -> bool:
    return connection._own().in_transaction


def _any_call(*args: Any) -> bool:
    return True


_POSTGRESQL_GATES: dict[str, Callable[[], contextlib.AbstractContextManager[Gate]]] = {
    "begin": lambda: gated(_psycopg_connection(), "set_autocommit", _leaving_autocommit, hold=True),
    "savepoint": lambda: gated(
        _driver_module(), "_execute", _sql_starts_with("SAVEPOINT"), hold=False
    ),
    "statement": lambda: gated(
        _driver_module(), "_execute", _sql_starts_with(SLEEP_SQL), hold=False
    ),
    "commit": lambda: gated(_psycopg_connection(), "commit", _in_transaction, hold=False),
    "rollback": lambda: gated(_psycopg_connection(), "rollback", _in_transaction, hold=False),
}
_MYSQL_GATES: dict[str, Callable[[], contextlib.AbstractContextManager[Gate]]] = {
    "begin": lambda: gated(_mysql_connection(), "begin", _any_call, hold=False),
    "savepoint": lambda: gated(
        _mysql_connection(), "execute", _sql_starts_with("SAVEPOINT"), hold=False
    ),
    "statement": lambda: gated(
        _mysql_connection(), "fetch_all", _sql_starts_with(SLEEP_SQL), hold=False
    ),
    "commit": lambda: gated(_mysql_connection(), "commit", _in_mysql_transaction, hold=False),
    "rollback": lambda: gated(_mysql_connection(), "rollback", _in_mysql_transaction, hold=False),
}
_ORACLE_GATES: dict[str, Callable[[], contextlib.AbstractContextManager[Gate]]] = {
    # Nothing is sent, so nothing waits there by itself.
    "begin": lambda: gated(_oracle_connection(), "begin", _any_call, hold=True),
    "savepoint": lambda: gated(
        _oracle_connection(), "_command", _sql_starts_with("SAVEPOINT"), hold=False
    ),
    "statement": lambda: gated(
        _oracle_connection(), "fetch_all", _sql_starts_with(SLEEP_SQL), hold=False
    ),
    "commit": lambda: gated(_oracle_connection(), "commit", _in_oracle_transaction, hold=False),
    "rollback": lambda: gated(_oracle_connection(), "rollback", _in_oracle_transaction, hold=False),
}
GATES = {"postgresql": _POSTGRESQL_GATES, "oracle": _ORACLE_GATES}.get(VENDOR, _MYSQL_GATES)


# --------------------------------------------------------------------------- outcomes
@dataclass(frozen=True)
class Cancelled:
    reached: bool
    """The cancellation point was reached before the task ended."""
    cancelled: bool
    cancelled_statements: list[str]
    """The SQL of the statements the cancellation interrupted (``query_finished`` events with a
    ``CancelledError``), savepoint ids normalized as in ``controls``."""
    error: BaseException | None
    """What the task raised instead of being cancelled (``None`` when it was cancelled)."""
    ran: list[str]
    rows: list[str]
    controls: list[str]
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot


async def _never() -> None:
    await asyncio.Event().wait()


async def _cancel(
    body: Callable[[], Coroutine[Any, Any, None]],
    table: str,
    ran: list[str],
    *,
    reached: asyncio.Event,
    cancel_at: asyncio.Event | None = None,
) -> Cancelled:
    """Run ``body`` in a task; when ``cancel_at`` is given, cancel the task once it is set (a gate
    cancels its own task). ``reached`` is the cancellation point (the gate's, or ``cancel_at``).
    Then collect the aftermath."""
    from asyncopation import observe

    baseline = await baseline_snapshot()
    recorder = Recorder()
    controller_reached = True
    with observe(recorder):
        task = asyncio.create_task(body())
        if cancel_at is not None:
            controller_reached = await first_of(cancel_at, task)
            task.cancel()
        await asyncio.wait([task], timeout=10.0)  # bounded: a missed gate must not hang the test
        if not task.done():
            task.cancel()
            await asyncio.wait([task])
    error = None if task.cancelled() else task.exception()
    return Cancelled(
        reached.is_set() and controller_reached,
        task.cancelled(),
        _cancelled_statements(recorder),
        error,
        list(ran),
        await committed_names(table),
        observed_controls(recorder),
        baseline,
        await settled_snapshot(baseline),
    )


def _cancelled_statements(recorder: Recorder) -> list[str]:
    finished = [
        event for event in recorder.finished if isinstance(event.error, asyncio.CancelledError)
    ]
    return [_normalized(event.sql) for event in finished]


def _normalized(sql: str) -> str:
    controls = normalized_controls([sql])
    return controls[0] if controls else sql


# --------------------------------------------------------------------------- scenarios
CANCEL_POINTS = [
    "mid-statement",
    "between-statements",
    "second-cancel-during-rollback",
    "during-begin",
    "during-savepoint",
    "during-commit",
    "during-hook",
]
BEFORE_COMMIT = [
    "mid-statement",
    "between-statements",
    "second-cancel-during-rollback",
    "during-begin",
    "during-savepoint",
]
"""Cancellation points before the COMMIT was sent: nothing is committed and no hook runs."""


async def cancel_block(point: str, table: str) -> Cancelled:
    """Cancel an ``async_atomic`` block at ``point`` (one of ``CANCEL_POINTS``)."""
    return await _SCENARIOS[point](table)


async def _mid_statement(table: str) -> Cancelled:
    from asyncopation import async_atomic, on_commit

    ran: list[str] = []

    async def body() -> None:
        async with async_atomic():
            await insert("a", table)
            await on_commit(partial(ran.append, "hook"))
            await sleep_statement()

    with GATES["statement"]() as gate:
        return await _cancel(body, table, ran, reached=gate.reached)


async def _between_statements(table: str) -> Cancelled:
    from asyncopation import async_atomic, on_commit

    ran: list[str] = []
    idle = asyncio.Event()

    async def body() -> None:
        async with async_atomic():
            await insert("a", table)
            await on_commit(partial(ran.append, "hook"))
            idle.set()
            await _never()

    return await _cancel(body, table, ran, reached=idle, cancel_at=idle)


async def _second_cancel_during_rollback(table: str) -> Cancelled:
    from asyncopation import async_atomic, on_commit

    ran: list[str] = []
    idle = asyncio.Event()

    async def body() -> None:
        async with async_atomic():
            await insert("a", table)
            await on_commit(partial(ran.append, "hook"))
            idle.set()
            await _never()

    with GATES["rollback"]() as gate:  # the second cancellation
        return await _cancel(body, table, ran, reached=gate.reached, cancel_at=idle)


async def _during_begin(table: str) -> Cancelled:
    from asyncopation import async_atomic, on_commit

    ran: list[str] = []

    async def body() -> None:
        async with async_atomic():
            await insert("a", table)
            await on_commit(partial(ran.append, "hook"))

    with GATES["begin"]() as gate:
        return await _cancel(body, table, ran, reached=gate.reached)


async def _during_savepoint(table: str) -> Cancelled:
    from asyncopation import async_atomic, on_commit

    ran: list[str] = []

    async def body() -> None:
        async with async_atomic():
            await insert("a", table)
            await on_commit(partial(ran.append, "outer"))
            async with async_atomic():
                await insert("b", table)

    with GATES["savepoint"]() as gate:
        return await _cancel(body, table, ran, reached=gate.reached)


async def _during_commit(table: str) -> Cancelled:
    from asyncopation import async_atomic, on_commit

    ran: list[str] = []

    async def body() -> None:
        async with async_atomic():
            await insert("a", table)
            await on_commit(partial(ran.append, "hook"))

    with GATES["commit"]() as gate:
        return await _cancel(body, table, ran, reached=gate.reached)


async def _during_hook(table: str) -> Cancelled:
    from asyncopation import async_atomic, on_commit

    ran: list[str] = []
    started = asyncio.Event()

    async def slow_hook() -> None:
        started.set()
        await _never()
        ran.append("slow")

    async def body() -> None:
        async with async_atomic():
            await insert("a", table)
            await on_commit(slow_hook)
            await on_commit(partial(ran.append, "after"))

    return await _cancel(body, table, ran, reached=started, cancel_at=started)


_SCENARIOS: dict[str, Callable[[str], Awaitable[Cancelled]]] = {
    "mid-statement": _mid_statement,
    "between-statements": _between_statements,
    "second-cancel-during-rollback": _second_cancel_during_rollback,
    "during-begin": _during_begin,
    "during-savepoint": _during_savepoint,
    "during-commit": _during_commit,
    "during-hook": _during_hook,
}

"""MySQL/MariaDB twins of PostgreSQL driver-contract scenarios (#7b): streams, transactions, values.

Each scenario drives one borrowed connection (or two borrows in a row) through a situation that
`tests/integration/drivers/test_postgresql_*.py` covers on PostgreSQL, and returns a frozen
description of the aftermath so that the test body stays a single `# when` / `# then` pair.

On MySQL/MariaDB a stream is unbuffered (`SSCursor`) by default and is drained when it is left
early (for at most 5 s outside a transaction or while cancelling, with no total bound inside a
transaction; a ROLLBACK with an unread stream discards the connection); a cancelled statement
closes the socket and asyncmy sends no `KILL` (ADR-0003 Decisions 5 and 7). Whether a session is
inside a transaction is read with `live_backend.IN_TRANSACTION_SQL`, never from
`information_schema.innodb_trx` (a cache).
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import time
import warnings
from collections.abc import AsyncGenerator, Generator
from dataclasses import dataclass
from typing import Any

from tests.support.aio import collect, wait_until
from tests.support.live_backend import in_open_transaction
from tests.support.mysql_env import (
    Row,
    connection_id,
    insert_named,
    kill_thread,
    my_settings,
    scratch_count,
    scratch_names,
    server_thread,
)
from tests.support.mysql_reference import RowsComparison, normalise, real_wrapper
from tests.support.mysql_scenarios import (
    LATE_ERROR_SQL,
    SERIES_SQL,
    SLOW_SERIES_SQL,
    error_of,
    flatten,
    stream_chunks,
)
from tests.support.mysql_values import TYPED_COLUMNS, TYPED_TABLE

# The integers 1..`%s` of the series, in order: a stream with one bound parameter.
BOUND_SERIES_SQL = f"SELECT n FROM ({SERIES_SQL}) AS s WHERE n <= %s ORDER BY n"
THREE_ROWS_SQL = "SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3"
TYPED_ROWS_SQL = f"SELECT id, {', '.join(TYPED_COLUMNS)} FROM {TYPED_TABLE} ORDER BY id"


@contextlib.contextmanager
def recorded_warnings() -> Generator[list[warnings.WarningMessage]]:
    """Every warning raised while active (all categories, never filtered out)."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        yield caught


def messages(caught: list[warnings.WarningMessage]) -> list[str]:
    return [f"{w.category.__name__}: {w.message}" for w in caught]


async def _drain(conn: Any, sql: str, chunk: int) -> list[list[Row]]:
    """Read a whole stream (raises what the stream raises)."""
    async with conn.stream(sql, None, chunk) as chunks:
        return await collect(chunks)


async def _open_stream(conn: Any, sql: str = SERIES_SQL, chunk: int = 10) -> tuple[Any, Any]:
    """Enter a stream and read its first chunk; the stream is left open (not exited)."""
    stream = conn.stream(sql, None, chunk)
    chunks = await stream.__aenter__()
    await anext(chunks)
    return stream, chunks


async def _health(driver: Any) -> tuple[int, list[Row], int, bool]:
    """(server thread id, `SELECT 1`, `@@autocommit`, inside a transaction) of the next borrower."""
    async with driver.connection() as conn:
        thread = await connection_id(conn)
        rows = await conn.fetch_all("SELECT 1", None)
        autocommit = (await conn.fetch_all("SELECT @@autocommit", None))[0][0]
        inside = await in_open_transaction(conn)
    return thread, rows, int(autocommit), inside


# --------------------------------------------------------------------------- streams
async def bound_stream_chunks(driver: Any, limit: int = 5, chunk: int = 2) -> list[list[Row]]:
    """The chunks of a stream whose statement binds one parameter (`n <= limit`)."""
    async with (
        driver.connection() as conn,
        conn.stream(BOUND_SERIES_SQL, (limit,), chunk) as chunks,
    ):
        return await collect(chunks)


@dataclass(frozen=True)
class StaleStream:
    stale_error: BaseException | None  # what touching A's stale stream raised
    b_rows: list[Row] | None  # B's statement after the stale stream was touched
    b_error: BaseException | None  # B's statement or commit failed
    committed: list[str]  # the scratch rows once B committed
    id_before: int  # B's server thread before the stale stream was touched
    id_after: int  # ... and after


async def use_stale_stream(
    driver: Any, table: str, *, close: bool, transactional: bool
) -> StaleStream:
    """Borrower A leaves a stream open (stale); B begins and writes; A iterates (or closes) its
    stale stream; B runs a statement and commits."""
    async with driver.connection() as a:
        if transactional:
            await a.begin()
        stream, chunks = await _open_stream(a)
    b_rows: dict[str, list[Row]] = {}
    async with driver.connection() as b:
        id_before = await connection_id(b)
        await b.begin()
        await insert_named(b, table, "b")
        stale_error = await error_of(stream.__aexit__(None, None, None) if close else anext(chunks))

        async def finish() -> None:
            b_rows["rows"] = await b.fetch_all("SELECT 2", None)
            await b.commit()

        b_error = await error_of(finish())
        id_after = await connection_id(b)
    with contextlib.suppress(Exception):
        await stream.__aexit__(None, None, None)  # best-effort cleanup of the stale stream
    return StaleStream(
        stale_error, b_rows.get("rows"), b_error, await scratch_names(table), id_before, id_after
    )


@dataclass(frozen=True)
class SavepointRecovery:
    error: BaseException | None  # what the failing stream raised
    second_rows: list[Row]  # a second stream on the same connection after ROLLBACK TO SAVEPOINT
    same_connection: bool
    warnings: list[str]


async def stream_failure_then_savepoint_rollback(driver: Any) -> SavepointRecovery:
    """begin, savepoint, a stream whose third row makes the server fail, roll back to the
    savepoint, stream again on the same connection, commit."""
    with recorded_warnings() as caught:
        async with driver.connection() as conn:
            before = await connection_id(conn)
            await conn.begin()
            await conn.savepoint("sp")
            error = await error_of(_drain(conn, LATE_ERROR_SQL, 1))
            await conn.rollback_to_savepoint("sp")
            second = await stream_chunks(conn, THREE_ROWS_SQL, 1)
            await conn.commit()
            same = before == await connection_id(conn)
        gc.collect()  # an unfinished cursor or result would warn right here
    return SavepointRecovery(error, flatten(second), same, messages(caught))


@dataclass(frozen=True)
class RawBeginStreamFailure:
    error: BaseException | None  # what the failing stream raised
    warnings: list[str]
    next_rows: list[Row]  # `SELECT 1` of the next borrower
    next_autocommit: int
    next_in_transaction: bool
    next_seen: int  # rows of the scratch table the next borrower counts
    committed: int  # rows of the scratch table on the admin connection


async def raw_begin_then_failing_stream(driver: Any, table: str) -> RawBeginStreamFailure:
    """`BEGIN` as plain SQL (the driver does not know about it), a write, then a stream whose
    third row makes the server fail; leave the borrow normally and look at the next borrower."""
    with recorded_warnings() as caught:
        async with driver.connection() as conn:
            await conn.execute("BEGIN", None)
            await insert_named(conn, table, "a")
            error = await error_of(_drain(conn, LATE_ERROR_SQL, 1))
        gc.collect()
    async with driver.connection() as conn:
        rows = await conn.fetch_all("SELECT 1", None)
        autocommit = (await conn.fetch_all("SELECT @@autocommit", None))[0][0]
        inside = await in_open_transaction(conn)
        seen = (await conn.fetch_all(f"SELECT COUNT(*) FROM {table}", None))[0][0]
    return RawBeginStreamFailure(
        error,
        messages(caught),
        rows,
        int(autocommit),
        inside,
        int(seen),
        await scratch_count(table),
    )


@dataclass(frozen=True)
class DrainKilled:
    exit_error: BaseException | None  # what leaving the stream raised
    swallowed_body_error: bool  # leaving returned true: the body's error would be suppressed
    elapsed: float  # from the KILL to the end of the leaving
    held_id: int
    next_id: int
    next_rows: list[Row]
    body_error_in_chain: bool  # the body's error is reachable from `exit_error`'s cause / context


def _in_chain(error: BaseException | None, wanted: BaseException) -> bool:
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        if error is wanted:
            return True
        seen.add(id(error))
        error = error.__cause__ or error.__context__
    return False


async def _end_within(task: asyncio.Task[Any], seconds: float) -> None:
    """Wait for `task`; past `seconds` cancel it, wait for it and fail (never a bare
    `CancelledError` from `task.exception()` later)."""
    done, _ = await asyncio.wait([task], timeout=seconds)
    if not done:
        task.cancel()
        await asyncio.wait([task])
        raise AssertionError(f"the task did not end within {seconds} s")


async def kill_during_the_drain(driver: Any, *, body_error: bool = False) -> DrainKilled:
    """Inside `begin()`, leave a stream of slow rows after its first chunk (the driver drains the
    rest) and KILL the server thread while the drain runs. With `body_error`, the stream is left
    the way an `async with` body raising `RuntimeError` leaves it."""
    async with driver.connection() as conn:
        held = await connection_id(conn)
        await conn.begin()
        thread = await server_thread(conn)
        stream, _ = await _open_stream(conn, SLOW_SERIES_SQL, 1)
        # The leaving reaches the drain's first read without yielding to the loop, so the
        # drain runs by the time the admin connection (several round trips) sends the KILL.
        raised = RuntimeError("the body failed")
        exc_info = (RuntimeError, raised, None) if body_error else (None, None, None)
        leaving = asyncio.create_task(stream.__aexit__(*exc_info))
        started = time.monotonic()
        try:
            await kill_thread(thread)
        finally:  # a failed KILL must not leave the drain running behind the borrow
            await _end_within(leaving, 30.0)
        elapsed = time.monotonic() - started
        exit_error = leaving.exception()
        swallowed = exit_error is None and bool(leaving.result())
    next_id, rows, _, _ = await _health(driver)
    return DrainKilled(
        exit_error, swallowed, elapsed, held, next_id, rows, _in_chain(exit_error, raised)
    )


@dataclass(frozen=True)
class DiscardedWithStream:
    warnings: list[str]
    held_id: int
    next_id: int


async def _killed_with_open_stream(driver: Any) -> int:
    """Borrow, open a stream of slow rows, KILL the server thread, leave the borrow without
    leaving the stream (its objects are dropped)."""
    async with driver.connection() as conn:
        held, thread = await connection_id(conn), await server_thread(conn)
        stream, chunks = await _open_stream(conn, SLOW_SERIES_SQL, 1)
        await kill_thread(thread)
        del stream, chunks
    return held


async def _cancelled_with_open_stream(driver: Any) -> int:
    """A task borrows, opens a stream and waits in its body; it is cancelled there."""
    ready = asyncio.Event()
    held: dict[str, int] = {}

    async def worker() -> None:
        async with driver.connection() as conn:
            held["id"] = await connection_id(conn)
            async with conn.stream(SERIES_SQL, None, 10) as chunks:
                await anext(chunks)
                ready.set()
                await asyncio.Event().wait()

    task = asyncio.create_task(worker())

    async def started() -> bool:
        return ready.is_set() or task.done()

    try:
        await wait_until(started)
    finally:  # the task is cancelled in its body, or when the wait failed
        task.cancel()
        await asyncio.wait([task])
    return held["id"]


async def warnings_after_discard(driver: Any, *, kill: bool) -> DiscardedWithStream:
    """Warnings seen once a connection with an open stream was discarded (its server thread
    killed, or its task cancelled) and everything was garbage collected."""
    leave = _killed_with_open_stream if kill else _cancelled_with_open_stream
    with recorded_warnings() as caught:
        held = await leave(driver)
        gc.collect()
        await asyncio.sleep(0)  # let the loop finalise the dropped async generators
        gc.collect()
    next_id, _, _, _ = await _health(driver)
    return DiscardedWithStream(messages(caught), held, next_id)


# --------------------------------------------------------------------------- transactions
@dataclass(frozen=True)
class RawBeginReleased:
    next_names: list[Row]  # the scratch rows the next borrower reads
    next_autocommit: int
    next_in_transaction: bool
    committed: int  # rows of the scratch table on the admin connection
    same_connection: bool  # the next borrower got the same server thread (rolled back, kept)


async def raw_begin_insert_exit(driver: Any, table: str) -> RawBeginReleased:
    """`BEGIN` as plain SQL, insert, leave the borrow normally; what the next borrower sees (on a
    one-connection pool, so it is the same connection unless the pool dropped it)."""
    async with driver.connection() as first:
        first_id = await connection_id(first)
        await first.execute("BEGIN", None)
        await insert_named(first, table, "a")
    async with driver.connection() as second:
        second_id = await connection_id(second)
        names = await second.fetch_all(f"SELECT name FROM {table}", None)
        autocommit = (await second.fetch_all("SELECT @@autocommit", None))[0][0]
        inside = await in_open_transaction(second)
    committed = await scratch_count(table)
    return RawBeginReleased(names, int(autocommit), inside, committed, first_id == second_id)


async def in_transaction_after(driver: Any, ending: str | None) -> bool:
    """Whether the session is inside a transaction after `begin()` (no statement of its own: the
    server reports `BEGIN` alone on MySQL and MariaDB), then `ending` (`"commit"`, `"rollback"`,
    or None to leave the transaction open)."""
    async with driver.connection() as conn:
        await conn.begin()
        if ending is not None:
            await getattr(conn, ending)()
        inside = await in_open_transaction(conn)
        await conn.rollback()
    return inside


# --------------------------------------------------------------------------- values
async def _via_fetch_all(conn: Any, sql: str) -> list[Row]:
    return await conn.fetch_all(sql, None)


async def _via_execute(conn: Any, sql: str) -> list[Row]:
    return (await conn.execute(sql, None)).rows


async def _via_stream(conn: Any, sql: str) -> list[Row]:
    return flatten(await stream_chunks(conn, sql, 2))


ROW_SOURCES = {"fetch_all": _via_fetch_all, "execute": _via_execute, "stream": _via_stream}


async def rows_through(driver: Any, source: str, sql: str) -> list[Row]:
    """The rows of `sql` read with `fetch_all`, `execute().rows` or a stream (flattened).

    An unknown `source` is refused before anything is borrowed."""
    if source not in ROW_SOURCES:
        raise ValueError(f"unknown source {source!r}; expected one of {sorted(ROW_SOURCES)}")
    async with driver.connection() as conn:
        return await ROW_SOURCES[source](conn, sql)


def row_types(rows: list[Any]) -> set[type]:
    return {type(row) for row in rows}


@dataclass(frozen=True)
class TzCase:
    """One cell of the USE_TZ / TIME_ZONE matrix (ADR-0003 validation)."""

    use_tz: bool
    db_time_zone: str | None  # DATABASES[alias]["TIME_ZONE"]
    settings_time_zone: str  # settings.TIME_ZONE


@contextlib.asynccontextmanager
async def _driver_under(case: TzCase) -> AsyncGenerator[Any]:
    from asyncopation.drivers.mysql import MySQLDriver

    settings_dict = my_settings(overrides={"TIME_ZONE": case.db_time_zone})
    driver = MySQLDriver.from_settings(
        "default", settings_dict, use_tz=case.use_tz, time_zone=case.settings_time_zone
    )
    await driver.open()
    try:
        yield driver
    finally:
        await driver.close()


async def _sync_rows_under(case: TzCase, sql: str) -> list[Row]:
    """The rows Django's sync cursor returns with these USE_TZ / TIME_ZONE settings."""
    from asgiref.sync import sync_to_async
    from django.test import override_settings

    def run() -> list[Row]:
        with override_settings(USE_TZ=case.use_tz, TIME_ZONE=case.settings_time_zone):
            wrapper = real_wrapper(overrides={"TIME_ZONE": case.db_time_zone})
            try:
                with wrapper.cursor() as cursor:
                    cursor.execute(sql)
                    return [tuple(row) for row in cursor.fetchall()]
            finally:
                wrapper.close()

    return await sync_to_async(run)()


async def compare_typed_rows_under(case: TzCase) -> RowsComparison:
    """Every typed row through the driver and through mysqlclient, under `case`."""
    async with _driver_under(case) as driver, driver.connection() as conn:
        async_rows = await conn.fetch_all(TYPED_ROWS_SQL, None)
    reference = await _sync_rows_under(case, TYPED_ROWS_SQL)
    return RowsComparison(normalise(async_rows), normalise(reference))

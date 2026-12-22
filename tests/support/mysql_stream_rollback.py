"""MySQL/MariaDB driver scenarios of ADR-0003 Decision 5 (amended 2026-12-01, #7b PR 2a): a
`rollback()` with an unbuffered stream still open discards the connection instead of draining it;
inside a transaction a drain has no total bound unless the task is being cancelled, and logs one
WARNING when it passes `_RECOVERY_TIMEOUT`; a capped or failed drain raises a disconnect-class
error; a connection another task still drains is aborted, never read twice nor returned in use.

Every function only *observes* and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import logging
import time
import warnings
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from tests.support.aio import swallow_a_cancellation
from tests.support.executors.ops import raised_by
from tests.support.live_backend import (
    FIVE_SECOND_DRAIN_SQL,
    IN_TRANSACTION_SQL,
    LOWERED_BOUND,
    MYSQL_DRIVER_LOGGER,
    ONE_SECOND_DRAIN_SQL,
    SHORT_STREAM_SQL,
    interrupted_sql,
)
from tests.support.logs import captured_logs
from tests.support.mysql_env import (
    RUN_ID,
    admin_query,
    connection_id,
    insert_named,
    scratch_names,
)
from tests.support.mysql_scenarios import SERIES_SQL, error_of, shrink_recovery_timeout
from tests.support.wire import count_aborts, count_writes


def _limited_series(rows: int) -> str:
    return f"SELECT n FROM ({SERIES_SQL}) AS s WHERE n <= {rows}"


# The streams of `rollback_with_an_open_stream`: (statement, rows per read). A ONE_SECOND drain is
# well past a lowered `_RECOVERY_TIMEOUT` of 0.2 s; a FIVE_SECOND one cannot be mistaken for a
# capped drain.
READS = {
    "partly": (ONE_SECOND_DRAIN_SQL, 1),
    "to_end": (SHORT_STREAM_SQL, 10),
    "exact_chunk": (_limited_series(10), 10),
}


@asynccontextmanager
async def _closing_task(make: Any) -> AsyncGenerator[asyncio.Task[Any]]:
    """A task running `make()`; cancelled and awaited when the block fails before it ended."""
    task = asyncio.create_task(make())
    try:
        yield task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _until_draining(conn: Any, closer: asyncio.Task[Any]) -> None:
    """Until another task has started draining a stream of `conn` (its error if it fails first)."""
    from tests.support.aio import wait_while_running

    async def draining() -> bool:
        return conn._draining > 0

    await wait_while_running(closer, draining, within=5.0)


@dataclass(frozen=True)
class RolledBackWithStream:
    error: BaseException | None
    warned: list[str]
    same_connection: bool
    committed: list[str]
    elapsed: float
    aborts: int  # calls of the transport's abort() during the rollback
    writes: int  # bytes written by the rollback
    in_transaction_after: bool | None  # the session's state right after it (None: dropped)


async def rollback_with_an_open_stream(
    driver: Any, table: str, *, read: str
) -> RolledBackWithStream:
    """BEGIN, a write, an unbuffered stream read `read` (`partly`, `to_end`: a short read reached
    the end, `exact_chunk`: one full read of exactly the rows there are), then `rollback()` on the
    connection while the stream is still open, then the stream is left."""
    sql, chunk = READS[read]
    async with driver.connection() as conn:
        held = await connection_id(conn)
        await conn.begin()
        await insert_named(conn, table, "a")
        manager = conn.stream(sql, None, chunk)
        chunks = await manager.__aenter__()
        await anext(chunks)
        aborts, writes = count_aborts(conn._raw), count_writes(conn._raw)
        started = time.monotonic()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            error = await error_of(conn.rollback())
        elapsed = time.monotonic() - started
        written = sum(writes)
        await manager.__aexit__(None, None, None)
        in_transaction = (
            bool((await conn.fetch_all(IN_TRANSACTION_SQL, None))[0][0])
            if conn._raw.connected
            else None
        )
    async with driver.connection() as conn:
        same = held == await connection_id(conn)
    return RolledBackWithStream(
        error,
        [str(w.message) for w in caught],
        same,
        await scratch_names(table),
        elapsed,
        len(aborts),
        written,
        in_transaction,
    )


@dataclass(frozen=True)
class LeftInTransaction:
    error: BaseException | None
    disconnect: bool
    same_connection: bool
    committed: list[str]
    warnings: list[str]
    warned_in_a_task: list[bool]
    warned_after: list[float]  # seconds from the start of leaving the stream to each WARNING
    elapsed: float
    aborts: int  # calls of the transport's abort() while the stream was left


async def leave_a_slow_stream_in_a_transaction(
    driver: Any,
    table: str,
    monkeypatch: Any,
    *,
    how: str,
    cancelling: bool = False,
    sql: str = ONE_SECOND_DRAIN_SQL,
    linger: float = 0.0,
    raw_sql: bool = False,
) -> LeftInTransaction:
    """BEGIN, a write, a stream of `sql` (unbuffered, or a call read by a buffered driver) left
    after its first row - by `break` (`how`
    is `"break"`) or by a body error that is handled (`"error"`) - then, after `linger` seconds,
    COMMIT, with `_RECOVERY_TIMEOUT` lowered. With `cancelling`, all of it runs in a task that
    swallowed a cancellation without `uncancel()` (it stays `cancelling()`). With `raw_sql` the
    transaction is opened and committed with SQL (`START TRANSACTION`, `COMMIT`) instead of
    `begin()` / `commit()`."""
    shrink_recovery_timeout(monkeypatch, LOWERED_BOUND)
    seen: dict[str, Any] = {"error": None, "elapsed": 0.0, "wall_start": 0.0, "aborts": []}

    async def body() -> int:
        if cancelling:
            await swallow_a_cancellation()
        async with driver.connection() as conn:
            held = await connection_id(conn)
            await (conn.execute("START TRANSACTION", None) if raw_sql else conn.begin())
            await insert_named(conn, table, "a")
            started = time.monotonic()
            seen["wall_start"] = time.time()  # log records carry wall-clock times
            seen["aborts"] = count_aborts(conn._raw)
            seen["error"] = await error_of(_leave(conn, how, sql))
            seen["elapsed"] = time.monotonic() - started
            await asyncio.sleep(linger)  # a warning timer that was not cancelled would fire here
            if seen["error"] is None:
                await (conn.execute("COMMIT", None) if raw_sql else conn.commit())
            return held

    with captured_logs(MYSQL_DRIVER_LOGGER) as records:
        held = await asyncio.create_task(body())
    async with driver.connection() as conn:
        same = held == await connection_id(conn)
    error = seen["error"]
    warned = [r for r in records if r.levelno == logging.WARNING]
    return LeftInTransaction(
        error,
        error is not None and driver.is_disconnect(error),
        same,
        await scratch_names(table),
        [r.getMessage() for r in warned],
        [bool(getattr(r, "in_task", True)) for r in warned],
        [r.created - seen["wall_start"] for r in warned],
        seen["elapsed"],
        len(seen["aborts"]),
    )


async def _leave(conn: Any, how: str, sql: str) -> None:
    if how == "break":
        async with conn.stream(sql, None, 1) as chunks:
            await anext(chunks)
        return
    try:
        async with conn.stream(sql, None, 1) as chunks:
            await anext(chunks)
            raise ValueError("handled")
    except ValueError:
        pass


@dataclass(frozen=True)
class Abandoned:
    error: BaseException | None
    aborts: int
    writes: int
    same_connection: bool


async def abandon_a_stream(driver: Any, *, how: str) -> Abandoned:
    """An unbuffered stream left after its first read by a body that is cancelled inside `begin()`
    (`how` is `"cancelled-in-transaction"`) or fails outside a transaction (`"failed-outside"`):
    a slow stream, whose rest is still on the wire, or with an `-at-end` suffix a short one whose
    first read reached the end of the result. `error` is what the stream's exit itself raised."""
    at_end = how.endswith("-at-end")
    sql, chunk = (SHORT_STREAM_SQL, 10) if at_end else (FIVE_SECOND_DRAIN_SQL, 1)
    cancelled = how.removesuffix("-at-end") == "cancelled-in-transaction"
    async with driver.connection() as conn:
        held = await connection_id(conn)
        if cancelled:
            await conn.begin()
        manager = conn.stream(sql, None, chunk)
        chunks = await manager.__aenter__()
        await anext(chunks)
        aborts, writes = count_aborts(conn._raw), count_writes(conn._raw)
        failure = asyncio.CancelledError() if cancelled else ValueError("body")
        # The exit returns False for the body's own failure (it propagates as the caller's); an
        # error of the close itself would be raised here.
        error = await raised_by(manager.__aexit__(type(failure), failure, None))
    async with driver.connection() as conn:
        same = held == await connection_id(conn)
    return Abandoned(error, len(aborts), sum(writes), same)


@dataclass(frozen=True)
class DrainedElsewhere:
    rollback_error: BaseException | None
    closer_error: BaseException | None
    writes_during_rollback: int
    committed: list[str]
    aborts: int


async def rollback_while_another_task_drains(
    driver: Any, table: str, *, sql: str = ONE_SECOND_DRAIN_SQL
) -> DrainedElsewhere:
    """BEGIN, a write, a slow stream whose close (a quiet one: its body failed, as a finalizer's
    `GeneratorExit`) runs in another task, then `rollback()` on the connection while that task
    drains: nothing may be written on the connection (no `COM_QUIT`). With a buffered driver `sql`
    is a call of `ONE_SECOND_SECOND_RESULT`, whose close reads the slow second result (that
    buffered cursor is not one of the connection's open cursors: only the drain flag tells)."""
    async with driver.connection() as conn:
        await conn.begin()
        await insert_named(conn, table, "a")
        manager = conn.stream(sql, None, 1)
        chunks = await manager.__aenter__()
        await anext(chunks)
        async with _closing_task(
            lambda: manager.__aexit__(GeneratorExit, GeneratorExit(), None)  # quiet, drains
        ) as closer:
            await _until_draining(conn, closer)
            writes, aborts = count_writes(conn._raw), count_aborts(conn._raw)
            rollback_error = await error_of(conn.rollback())
            count, aborted = sum(writes), len(aborts)  # the rollback's own, not the cleanup's
            closer_error = await error_of(asyncio.wait_for(closer, 5))
    return DrainedElsewhere(
        rollback_error, closer_error, count, await scratch_names(table), aborted
    )


@dataclass(frozen=True)
class ReturnedWhileDraining:
    return_seconds: float
    closer_error: BaseException | None
    closer_seconds: float
    aborts: int
    draining_left: int
    same_connection: bool
    committed: list[str]


# Stored procedures of `create_two_result_calls` (named per run: concurrent checkouts share the
# database): calls that return two result sets, the second slow - about 5 s or 1 s (a buffered
# cursor reads the first when it runs; its close reads the second) - and one whose second result
# is an error (`SIGNAL` with the given code).
SLOW_SECOND_RESULT = f"asyncopation_slow_second_result_{RUN_ID}"
ONE_SECOND_SECOND_RESULT = f"asyncopation_one_second_second_result_{RUN_ID}"
FAILING_SECOND_RESULT = f"asyncopation_failing_second_result_{RUN_ID}"


async def create_two_result_calls() -> None:
    await drop_two_result_calls()
    await admin_query(
        f"CREATE PROCEDURE {SLOW_SECOND_RESULT}() "
        f"BEGIN SELECT 1 AS first_result; {FIVE_SECOND_DRAIN_SQL}; END"
    )
    await admin_query(
        f"CREATE PROCEDURE {ONE_SECOND_SECOND_RESULT}() "
        f"BEGIN SELECT 1 AS first_result; {ONE_SECOND_DRAIN_SQL}; END"
    )
    await admin_query(
        f"CREATE PROCEDURE {FAILING_SECOND_RESULT}(IN code INT) BEGIN SELECT 1 AS first_result; "
        "SIGNAL SQLSTATE 'HY000' SET MYSQL_ERRNO = code, MESSAGE_TEXT = 'the call failed'; END"
    )


async def drop_two_result_calls() -> None:
    await admin_query(f"DROP PROCEDURE IF EXISTS {SLOW_SECOND_RESULT}")
    await admin_query(f"DROP PROCEDURE IF EXISTS {ONE_SECOND_SECOND_RESULT}")
    await admin_query(f"DROP PROCEDURE IF EXISTS {FAILING_SECOND_RESULT}")


async def return_while_another_task_drains(
    driver: Any, table: str, *, sql: str = FIVE_SECOND_DRAIN_SQL
) -> ReturnedWhileDraining:
    """BEGIN, a write, a slow stream whose quiet close drains in another task, then the borrow
    ends (what a pin exit whose wait for that close was cancelled does): the return must abort the
    connection instead of reading it too, so the other task ends at once and the next borrower
    gets a new connection. With a buffered driver `sql` is a call of `SLOW_SECOND_RESULT`, whose
    close reads the slow second result."""
    borrow = driver.connection()
    conn = await borrow.__aenter__()
    returned_at: float | None = None
    try:
        held = await connection_id(conn)
        await conn.begin()
        await insert_named(conn, table, "a")
        manager = conn.stream(sql, None, 1)
        chunks = await manager.__aenter__()
        await anext(chunks)
        async with _closing_task(
            lambda: manager.__aexit__(GeneratorExit, GeneratorExit(), None)  # quiet, drains
        ) as closer:
            await _until_draining(conn, closer)
            aborts = count_aborts(conn._raw)
            started = time.monotonic()
            returned_at = started
            await borrow.__aexit__(None, None, None)
            returned = time.monotonic() - started
            closer_error = await error_of(asyncio.wait_for(closer, 5))
            closer_seconds = time.monotonic() - started
    finally:
        if returned_at is None:  # failed before the return: end the borrow (and its BEGIN)
            await raised_by(borrow.__aexit__(None, None, None))
    async with driver.connection() as other:
        same = held == await connection_id(other)
    return ReturnedWhileDraining(
        returned,
        closer_error,
        closer_seconds,
        len(aborts),
        conn._draining,
        same,
        await scratch_names(table),
    )


async def explicit_close_elsewhere_at_rollback_and_return(driver: Any, table: str) -> Any:
    """BEGIN, a write, a slow unbuffered stream that another task closes explicitly (a non-quiet
    close: no body error), then `rollback()` while that task drains and the connection's return
    to the pool at once (before that task resumes): what the other task's close raises."""
    borrow = driver.connection()
    conn = await borrow.__aenter__()
    returned = False
    try:
        await conn.begin()
        await insert_named(conn, table, "a")
        manager = conn.stream(FIVE_SECOND_DRAIN_SQL, None, 1)
        await manager.__aenter__()
        async with _closing_task(lambda: manager.__aexit__(None, None, None)) as closer:
            await _until_draining(conn, closer)
            await conn.rollback()  # aborts: the other task's read fails once it resumes
            returned = True
            await borrow.__aexit__(None, None, None)  # released before that task resumes
            return await error_of(asyncio.wait_for(closer, 5))
    finally:
        if not returned:  # failed before the return: end the borrow (and its BEGIN)
            await raised_by(borrow.__aexit__(None, None, None))


@dataclass(frozen=True)
class RolledBackAfterDrain:
    error: BaseException | None
    same_connection: bool
    committed: list[str]


async def rollback_after_a_finished_drain(driver: Any, table: str) -> RolledBackAfterDrain:
    """BEGIN, a write, a short stream left after its first row (its drain completes), then
    `rollback()`: with no drain under way any more the ROLLBACK is sent on the same connection."""
    async with driver.connection() as conn:
        held = await connection_id(conn)
        await conn.begin()
        await insert_named(conn, table, "a")
        async with conn.stream(SHORT_STREAM_SQL, None, 1) as chunks:
            await anext(chunks)
        error = await error_of(conn.rollback())
    async with driver.connection() as conn:
        same = held == await connection_id(conn)
    return RolledBackAfterDrain(error, same, await scratch_names(table))


async def cancelled_discard(driver: Any) -> tuple[bool, bool]:
    """`_discard()` whose `ensure_closed()` is cancelled: (cancellation propagated, connection
    still open afterwards)."""
    async with driver.connection() as conn:
        raw = conn._raw

        async def cancelled_close() -> None:
            raise asyncio.CancelledError

        raw.ensure_closed = cancelled_close
        try:
            await conn._discard()
        except asyncio.CancelledError:
            propagated = True
        else:
            propagated = False
        return propagated, bool(raw.connected)


# --------------------------------------------------------------------------- asyncmy pins
@dataclass(frozen=True)
class ClosedConnectionFacts:
    commit_error: BaseException | None
    rollback_error: BaseException | None
    writes_by_close: int
    writes_by_ensure_closed: int


async def asyncmy_closed_connection_facts(driver: Any) -> ClosedConnectionFacts:
    """What the driver relies on: `Connection.close()` writes nothing (no `COM_QUIT`) while
    `ensure_closed()` writes it, and `commit()` / `rollback()` raise on a closed connection."""
    async with driver.connection() as first, driver.connection() as second:
        closed_writes = count_writes(first._raw)
        first._raw.close()
        quit_writes = count_writes(second._raw)
        await second._raw.ensure_closed()
        raw = first._raw
        commit_error = await error_of(raw.commit())
        rollback_error = await error_of(raw.rollback())
    return ClosedConnectionFacts(commit_error, rollback_error, len(closed_writes), len(quit_writes))


async def asyncmy_short_read_consumes_the_end(driver: Any) -> tuple[int, bool]:
    """An unbuffered `fetchmany(10)` over 5 rows returns them and has read the end of the result
    (no unbuffered result is left active)."""
    from asyncmy.cursors import SSCursor

    async with driver.connection() as conn:
        cursor = conn._raw.cursor(SSCursor)
        await cursor.execute(SHORT_STREAM_SQL)
        rows = await cursor.fetchmany(10)
        active = bool(cursor._result.unbuffered_active)
        await cursor.close()
    return len(rows), active


@dataclass(frozen=True)
class MidResultFacts:
    ensure_closed_writes: int
    ensure_closed_seconds: float
    rollback_warnings: list[str]
    rows_after_rollback: list[Any]
    transport_has_abort: bool


async def asyncmy_facts_with_an_active_result(driver: Any) -> MidResultFacts:
    """With an unbuffered result still on the wire: `ensure_closed()` writes one packet (COM_QUIT)
    and returns without draining; `rollback()` warns and drains first (the connection answers the
    next statement: why the driver checks its open streams itself); the transport offers
    `abort()`."""
    from asyncmy.cursors import SSCursor

    async with driver.connection() as first, driver.connection() as second:
        raw = first._raw
        has_abort = callable(getattr(raw._transport, "abort", None))
        cursor = raw.cursor(SSCursor)
        await cursor.execute(ONE_SECOND_DRAIN_SQL)
        await cursor.fetchmany(1)
        writes = count_writes(raw)
        started = time.monotonic()
        await raw.ensure_closed()
        seconds = time.monotonic() - started
        other = second._raw
        cursor = other.cursor(SSCursor)
        await cursor.execute(_limited_series(500))
        await cursor.fetchmany(1)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            await other.rollback()
        rows = await second.fetch_all("SELECT 1", None)
    return MidResultFacts(len(writes), seconds, [str(w.message) for w in caught], rows, has_abort)


async def asyncmy_abort_wakes_a_waiting_read(driver: Any) -> tuple[Any, float]:
    """A task drains an unbuffered result (`cursor.close()` waiting for the server's next rows);
    another aborts the transport: (the error the read fails with, seconds until it failed)."""
    from asyncmy.cursors import SSCursor

    async with driver.connection() as conn:
        raw = conn._raw
        cursor = raw.cursor(SSCursor)
        await cursor.execute(FIVE_SECOND_DRAIN_SQL)
        await cursor.fetchmany(1)
        async with _closing_task(cursor.close) as reader:
            # Most likely the reader now waits for the server's next packet; the outcome does not
            # depend on it (a read that starts after the abort fails at once as well).
            await asyncio.sleep(0.05)
            started = time.monotonic()
            raw._transport.abort()
            error = await error_of(asyncio.wait_for(reader, 5))
            seconds = time.monotonic() - started
        raw.close()
    return error, seconds


@dataclass(frozen=True)
class ErrorPacketFacts:
    code: int | None  # of the error the drain read
    active_after: bool  # an unbuffered result still active after it
    next_rows: list[Any]
    warned: list[str]


async def asyncmy_error_packet_ends_an_unbuffered_result(driver: Any) -> ErrorPacketFacts:
    """An unbuffered result the server interrupts (`max_execution_time` / `max_statement_time`)
    while `cursor.close()` drains it: the error packet ends the result (asyncmy clears
    `unbuffered_active`), so the next statement runs at once and nothing warns - why the driver
    keeps a connection after an error the server reported."""
    from asyncmy.cursors import SSCursor

    async with driver.connection() as conn:
        raw = conn._raw
        cursor = raw.cursor(SSCursor)
        await cursor.execute(interrupted_sql(FIVE_SECOND_DRAIN_SQL, 0.5))
        await cursor.fetchmany(1)
        error = await error_of(cursor.close())
        active = bool(cursor._result is not None and cursor._result.unbuffered_active)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            rows = await conn.fetch_all("SELECT 1", None)
    code = error.args[0] if error is not None else None
    return ErrorPacketFacts(code, active, rows, [str(w.message) for w in caught])


@dataclass(frozen=True)
class FailedCall:
    error: BaseException | None  # what leaving the stream raised
    connected: bool  # the connection after the close


async def buffered_call_failing_after_its_first_result(driver: Any, code: int) -> FailedCall:
    """Inside `begin()`, a buffered stream of a call whose second result is the server error
    `code`; its body fails after the first row, so the close (quiet) reads the second result and
    meets the error."""
    async with driver.connection() as conn:
        await conn.begin()
        error = await raised_by(_fail_a_call_body(conn, code))
        connected = bool(conn._raw.connected)
        await raised_by(conn.rollback())
    return FailedCall(error, connected)


async def _fail_a_call_body(conn: Any, code: int) -> None:
    async with conn.stream(f"CALL {FAILING_SECOND_RESULT}({code})", None, 1) as chunks:
        await anext(chunks)
        raise ValueError("the body failed")

"""`async_atomic` blocks that end with a stream still open (ADR-0001 Decisions 7 and 10b, ADR-0003
Decision 5, ADR-0005 Decisions 1 and 7, ADR-0011 Decisions 3, 8, 11 and 12, amended 2026-12-01,
#7 PR 2a), on PostgreSQL, MySQL and MariaDB.

A slow stream produces wide rows one at a time, so on MySQL / MariaDB draining it takes seconds,
while PostgreSQL closes its cursor at once. The scenarios time the block's exit and record the
transaction statements an observer saw, the committed names, the server session before and after,
and the exceptions that left each block. Every function only *observes* and returns an outcome;
the tests assert, and say themselves where the backends differ (no expectation lives here).
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from functools import partial
from typing import Any

from tests.support.aio import (
    swallow_a_cancellation,
    wait_while_running,
    yield_to_the_loop,
)
from tests.support.executors.ops import raised_by
from tests.support.hooks.events import Recorder
from tests.support.live_backend import (
    FIVE_SECOND_DRAIN_SQL,
    IS_MYSQL_FAMILY,
    MYSQL_DRIVER_LOGGER,
    ONE_SECOND_DRAIN_SQL,
    SHORT_STREAM_SQL,
    backend_ends,
    backend_id,
    interrupted_sql,
    lower_drain_bounds,
    terminate_backend,
)
from tests.support.logs import captured_logs
from tests.support.transaction.live_sql import (
    PoolSnapshot,
    ScenarioError,
    backend_pid,
    baseline_snapshot,
    committed_names,
    current,
    insert,
    insert_sql,
    observed_controls,
    settled_snapshot,
    sync_sql,
)
from tests.support.wire import count_aborts, count_writes


async def _leave_open(sql: str, chunk: int = 1) -> tuple[Any, Any]:
    """Enter a stream on the current executor, read its first chunk and leave it open."""
    manager = current().stream(sql, None, chunk)
    chunks = await manager.__aenter__()
    await anext(chunks)
    return manager, chunks


async def _rows(sql: str) -> AsyncGenerator[Any]:
    """An async generator holding a stream of the current executor (what `aiterator` will be)."""
    async with current().stream(sql, None, 1) as chunks:
        async for chunk in chunks:
            yield chunk


def _wire(executor: Any) -> Any:
    """The asyncmy connection under a pinned executor (MySQL / MariaDB), else None."""
    return getattr(executor._connection, "_raw", None) if IS_MYSQL_FAMILY else None


async def _lock_wait(table: str, name: str) -> float:
    """How long another session waits to insert `name` (it waits while an uncommitted insert of the
    same key holds its lock); the row is removed again."""
    started = time.monotonic()
    await sync_sql(insert_sql(table), (name,))
    waited = time.monotonic() - started
    await sync_sql(f"DELETE FROM {table} WHERE name = %s", (name,))
    return waited


async def _next_pid() -> int:
    from asyncopation.connection.executor import BorrowedExecutor

    return await backend_id(BorrowedExecutor("default"))


def _rollbacks(recorder: Recorder) -> list[Any]:
    return [e for e in recorder.finished if e.sql.strip().upper() == "ROLLBACK"]


def _drain_warnings(records: list[Any]) -> int:
    return len([r for r in records if r.levelname == "WARNING" and r.name == MYSQL_DRIVER_LOGGER])


async def _until_closing(executor: Any, closer: asyncio.Task[Any]) -> None:
    """Until the other task's close has begun (or already ended without an error); that task's
    own error if it failed first."""

    async def closing() -> bool:
        ended = closer.done() and not closer.cancelled() and closer.exception() is None
        return bool(executor._closing) or ended

    await wait_while_running(closer, closing, within=5.0)


async def _started(event: asyncio.Event, task: asyncio.Task[Any]) -> None:
    """Until `event` is set while `task` runs (its own error if it fails first)."""

    async def is_set() -> bool:
        return event.is_set()

    await wait_while_running(task, is_set, within=10.0)


# --------------------------------------------------------------------------- outermost ROLLBACK
@dataclass(frozen=True)
class OutermostExit:
    error: BaseException | None
    elapsed: float
    controls: list[str]
    rollback_kinds: list[str]
    rollback_errors: list[BaseException | None]
    committed: list[str]
    lock_wait: float
    same_connection: bool
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot
    writes: int | None  # bytes written on the block's connection by the end of its ROLLBACK event
    aborts: int | None  # transport aborts on it (MySQL / MariaDB)
    last_finished: list[str]  # the last two events that finished: "stream" or their SQL


async def outermost_exit_with_an_open_stream(
    table: str, *, how: str, sql: str = FIVE_SECOND_DRAIN_SQL, chunk: int = 1
) -> OutermostExit:
    """An outermost block writes `a`, leaves a stream open after its first chunk and ends by an
    exception (`how` is `"error"`), by a cancellation (`"cancel"`), or by a second cancellation
    landing on its ROLLBACK (`"second-cancel"`, from an observer of the ROLLBACK)."""
    from asyncopation import async_atomic, observe

    baseline = await baseline_snapshot()
    recorder = Recorder()
    entered = asyncio.Event()
    seen: dict[str, Any] = {"writes": None, "aborts": None}

    async def block() -> None:
        async with async_atomic():
            seen["pid"] = await backend_pid()
            await insert("a", table)
            await _leave_open(sql, chunk)
            raw = _wire(current())
            if raw is not None:
                seen["writes"], seen["aborts"] = count_writes(raw), count_aborts(raw)
            entered.set()
            if how == "error":
                raise ScenarioError("boom")
            await asyncio.sleep(3600)

    def on_rollback(event: Any) -> None:
        if event.sql.strip().upper() != "ROLLBACK":
            return
        if event.name == "query_started" and how == "second-cancel":
            seen["task"].cancel()
        if event.name == "query_finished" and seen["writes"] is not None:
            seen["writes_at_rollback"] = sum(seen["writes"])  # not the pool return's ROLLBACK

    with observe(recorder), observe(on_rollback):
        task = seen["task"] = asyncio.create_task(block())
        await _started(entered, task)
        started = time.monotonic()
        if how != "error":
            task.cancel()
        error = await raised_by(task)
        elapsed = time.monotonic() - started
    committed = await committed_names(table)
    lock_wait = await _lock_wait(table, "a")
    same = seen["pid"] == await _next_pid()
    rollbacks = _rollbacks(recorder)
    return OutermostExit(
        error,
        elapsed,
        observed_controls(recorder),
        [e.kind for e in rollbacks],
        [e.error for e in rollbacks],
        committed,
        lock_wait,
        same,
        baseline,
        await settled_snapshot(baseline),
        seen.get("writes_at_rollback"),
        None if seen["aborts"] is None else len(seen["aborts"]),
        ["stream" if e.sql == sql else e.sql.strip().upper() for e in recorder.finished][-2:],
    )


# --------------------------------------------------------------------------- the transaction goes on
@dataclass(frozen=True)
class ContinuingExit:
    error: BaseException | None
    committed: list[str]
    warnings: int
    elapsed: float


async def transaction_continues_past_a_drain(
    table: str, monkeypatch: Any, *, path: str
) -> ContinuingExit:
    """A drain longer than the (lowered) bound on a path where the transaction goes on: `path` is
    `"commit"` (a stream left open when the block commits), `"release"` (left open in a nested
    block that releases its savepoint), `"break"` (the stream's `async with` left early inside the
    block), `"handled"` (a body error inside the stream, caught in the block) or `"generator"` (an
    async generator holding the stream, closed with `aclose()` inside the block)."""
    from asyncopation import async_atomic

    lower_drain_bounds(monkeypatch)

    async def nested() -> None:
        async with async_atomic():
            await _leave_open(ONE_SECOND_DRAIN_SQL)

    async def break_out() -> None:
        async with current().stream(ONE_SECOND_DRAIN_SQL, None, 1) as chunks:
            await anext(chunks)

    async def handled() -> None:
        with contextlib.suppress(ScenarioError):
            async with current().stream(ONE_SECOND_DRAIN_SQL, None, 1) as chunks:
                await anext(chunks)
                raise ScenarioError("handled")

    async def generator() -> None:
        rows = _rows(ONE_SECOND_DRAIN_SQL)
        await anext(rows)
        await rows.aclose()

    steps = {
        "commit": partial(_leave_open, ONE_SECOND_DRAIN_SQL),
        "release": nested,
        "break": break_out,
        "handled": handled,
        "generator": generator,
    }

    async def block() -> None:
        async with async_atomic():
            await insert("a", table)
            await steps[path]()

    started = time.monotonic()
    with captured_logs(MYSQL_DRIVER_LOGGER) as records:
        error = await raised_by(block())
    elapsed = time.monotonic() - started
    return ContinuingExit(error, await committed_names(table), _drain_warnings(records), elapsed)


@dataclass(frozen=True)
class DrainCancelled:
    error: BaseException | None
    elapsed: float
    controls: list[str]
    committed: list[str]
    warnings: int
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot


async def drain_cancelled_by_a_timeout(table: str, monkeypatch: Any) -> DrainCancelled:
    """A block writes `a`, leaves a slow stream open and exits normally, so its COMMIT path drains
    the stream with no total bound; an enclosing `asyncio.timeout` fires 0.6 s later, during that
    drain (MySQL / MariaDB; PostgreSQL closes its cursor and commits at once)."""
    from asyncopation import async_atomic, observe

    lower_drain_bounds(monkeypatch)
    baseline = await baseline_snapshot()
    recorder = Recorder()

    async def run() -> None:
        async with asyncio.timeout(None) as deadline:
            async with async_atomic():
                await insert("a", table)
                await _leave_open(FIVE_SECOND_DRAIN_SQL)
                deadline.reschedule(asyncio.get_running_loop().time() + 0.6)

    started = time.monotonic()
    with observe(recorder), captured_logs(MYSQL_DRIVER_LOGGER) as records:
        error = await raised_by(run())
    elapsed = time.monotonic() - started
    return DrainCancelled(
        error,
        elapsed,
        observed_controls(recorder),
        await committed_names(table),
        _drain_warnings(records),
        baseline,
        await settled_snapshot(baseline),
    )


# --------------------------------------------------------------------------- nested cancellation
@dataclass(frozen=True)
class NestedTimeout:
    nested_error: BaseException | None
    outer_error: BaseException | None
    final_error: BaseException | None
    rollback_exc: BaseException | None
    elapsed: float
    controls: list[str]
    committed: list[str]
    statement_error: BaseException | None


async def nested_block_cancelled_by_a_timeout(
    table: str, monkeypatch: Any, *, rows: str, around: str, after: str = "nothing"
) -> NestedTimeout:
    """An outer block writes `a`; a nested block (with a savepoint) writes `b`, leaves a stream
    open (`rows`: `"slow"`, about 5 s to drain, or `"short"`, read to its end) and waits until an
    `asyncio.timeout` cancels it 0.1 s after the stream opened. `around` is `"outer"` (the timeout
    covers the outer block too) or `"nested"` (only the nested block; the outer block catches the
    `TimeoutError` and then runs a statement (`after="statement"`) or nothing more)."""
    from asyncopation import async_atomic, observe

    lower_drain_bounds(monkeypatch)
    recorder = Recorder()
    seen: dict[str, Any] = {"nested": None, "outer": None, "rollback_exc": None, "statement": None}
    sql, chunk = (FIVE_SECOND_DRAIN_SQL, 1) if rows == "slow" else (SHORT_STREAM_SQL, 10)

    async def nested_block(deadline: Any) -> None:
        try:
            async with async_atomic():
                await insert("b", table)
                await _leave_open(sql, chunk)
                deadline.reschedule(asyncio.get_running_loop().time() + 0.1)
                await asyncio.sleep(3600)
        except BaseException as exc:
            seen["nested"] = exc
            transaction = current().transaction
            seen["rollback_exc"] = None if transaction is None else transaction.rollback_exc
            raise

    async def outer_block(deadline: Any) -> None:
        try:
            async with async_atomic():
                await insert("a", table)
                if around == "outer":
                    await nested_block(deadline)
                    return
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(None) as own:
                        await nested_block(own)
                if after == "statement":
                    seen["statement"] = await raised_by(insert("c", table))
        except BaseException as exc:
            seen["outer"] = exc
            raise

    async def run() -> None:
        async with asyncio.timeout(None) as deadline:
            await outer_block(deadline)

    started = time.monotonic()
    with observe(recorder):
        final = await raised_by(run())
    elapsed = time.monotonic() - started
    return NestedTimeout(
        seen["nested"],
        seen["outer"],
        final,
        seen["rollback_exc"],
        elapsed,
        observed_controls(recorder),
        await committed_names(table),
        seen["statement"],
    )


# --------------------------------------------------------------------------- a cancelling task
@dataclass(frozen=True)
class CancellingTask:
    error: BaseException | None
    notes: list[str]
    controls: list[str]
    committed: list[str]
    elapsed: float


async def block_in_a_cancelling_task(
    table: str, monkeypatch: Any, *, how: str, body: str = "left-open", rows: str = "paced"
) -> CancellingTask:
    """A block that writes `a` and leaves a stream (`rows`: `"paced"`, about 1 s to drain, or
    `"slow"`, about 5 s; `body` is `"left-open"`: left open when the block exits normally, or
    `"failed"`: the stream's body raises `ScenarioError`), run in a task that is cancelling: `how`
    is `"swallowed"` (a cancellation caught without `uncancel()`), `"uncancelled"` (caught and
    `uncancel()`-ed) or `"cleanup"` (the block runs inside `except asyncio.CancelledError:` before
    the cancellation is re-raised)."""
    from asyncopation import async_atomic, observe

    lower_drain_bounds(monkeypatch)
    recorder = Recorder()
    seen: dict[str, Any] = {}
    waiting = asyncio.Event()
    sql = ONE_SECOND_DRAIN_SQL if rows == "paced" else FIVE_SECOND_DRAIN_SQL

    async def the_block() -> None:
        async with async_atomic():
            await insert("a", table)
            if body == "left-open":
                await _leave_open(sql)
                return
            async with current().stream(sql, None, 1) as chunks:
                await anext(chunks)
                raise ScenarioError("boom")

    async def runner() -> None:
        task = asyncio.current_task()
        assert task is not None
        if how == "cleanup":
            try:
                waiting.set()
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                seen["error"] = await raised_by(the_block())
                raise
        await swallow_a_cancellation()
        if how == "uncancelled":
            task.uncancel()
        seen["error"] = await raised_by(the_block())

    started = time.monotonic()
    with observe(recorder):
        task = asyncio.create_task(runner())
        if how == "cleanup":
            await _started(waiting, task)
            task.cancel()
        await raised_by(task)
    elapsed = time.monotonic() - started
    error = seen["error"]
    return CancellingTask(
        error,
        list(getattr(error, "__notes__", [])),
        observed_controls(recorder),
        await committed_names(table),
        elapsed,
    )


# --------------------------------------------------------------------------- another task's close
@dataclass(frozen=True)
class ClosedElsewhere:
    error: BaseException | None
    closer_error: BaseException | None
    elapsed: float
    controls: list[str]
    committed: list[str]
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot
    rollback_kinds: list[str]
    rollback_errors: list[BaseException | None]
    session_ended: bool | None  # asked only with `check_session`
    writes: int | None  # bytes written on the block's connection from the end on (MySQL / MariaDB)
    notes: list[str]  # the notes of the block's error
    closer_elapsed: float  # from the start of the block's end to the end of the other task's close


async def stream_closed_by_another_task(
    table: str,
    monkeypatch: Any,
    *,
    level: str,
    how: str,
    check_session: bool = False,
    wait: float | None = None,
) -> ClosedElsewhere:
    """A block writes `a` and reads the first row of a slow stream held by an async generator;
    another task closes that generator (`aclose()`, as the loop's finalizer does) and drains, and
    then the block ends. `how` is:

    - `"cancel"`: the block's task is cancelled while it waits;
    - `"second-cancel"`: cancelled, and cancelled again once its exit waits within the bound;
    - `"error"`: the block raises `ScenarioError` (no cancellation);
    - `"error-then-cancel"`: the block raises `ScenarioError`, and its task is cancelled while the
      exit (a ROLLBACK TO SAVEPOINT at `level="nested"`) waits for the other task's close;
    - `"swallowed"`: the task swallowed a cancellation earlier and the block exits normally;
    - `"commit"`: the block exits normally (no cancellation);
    - `"cancel-at-commit"`: the block exits normally, and its task is cancelled while the COMMIT
      path waits for the other task's close;
    - `"killed"`: the block's server session is killed while the other task drains, then the
      block exits normally (the drain fails with a lost connection, not a bound).

    `level` is `"outermost"` (the stream belongs to the outer block) or `"nested"` (to a nested
    block with a savepoint). `wait` replaces the lowered bound of the executor's wait. With
    `check_session` the server is asked whether the block's session ended (it waits up to 3 s for
    that)."""
    from asyncopation import async_atomic, observe

    lower_drain_bounds(monkeypatch)
    if wait is not None:
        monkeypatch.setattr("asyncopation.connection.executor.STREAM_CLOSE_WAIT", wait)
    baseline = await baseline_snapshot()
    recorder = Recorder()
    handed_over = asyncio.Event()
    killed = asyncio.Event()
    seen: dict[str, Any] = {"writes": None}

    async def hand_over() -> None:
        executor = current()
        generator = _rows(FIVE_SECOND_DRAIN_SQL)
        await anext(generator)
        seen["closer"] = asyncio.create_task(generator.aclose())
        await _until_closing(executor, seen["closer"])
        raw = _wire(executor)
        if raw is not None:
            seen["writes"] = count_writes(raw)
        handed_over.set()
        if how == "killed":
            await killed.wait()
        if how in ("error", "error-then-cancel"):
            raise ScenarioError("boom")
        if how in ("cancel", "second-cancel"):
            await asyncio.sleep(3600)

    async def block() -> None:
        if how == "swallowed":
            await swallow_a_cancellation()
        async with async_atomic():
            seen["pid"] = await backend_pid()
            await insert("a", table)
            if level == "outermost":
                await hand_over()
                return
            async with async_atomic():
                await hand_over()

    with observe(recorder):
        task = asyncio.create_task(block())
        await _started(handed_over, task)
        if how == "killed":
            await terminate_backend(seen["pid"])
            killed.set()
        started = time.monotonic()
        if how in ("cancel", "second-cancel", "cancel-at-commit", "error-then-cancel"):
            # The block's task now waits where `how` says (in its sleep, or in its exit for
            # "cancel-at-commit" and "error-then-cancel"): it got there with no I/O on the way.
            await yield_to_the_loop()
            task.cancel()
        if how == "second-cancel":
            await yield_to_the_loop()  # the exit now waits within the bound for the other close
            task.cancel()
        error = await raised_by(task)
        elapsed = time.monotonic() - started
    closer_error = await raised_by(asyncio.wait_for(seen["closer"], 10))
    closer_elapsed = time.monotonic() - started
    rollbacks = _rollbacks(recorder)
    return ClosedElsewhere(
        error,
        closer_error,
        elapsed,
        observed_controls(recorder),
        await committed_names(table),
        baseline,
        await settled_snapshot(baseline),
        [e.kind for e in rollbacks],
        [e.error for e in rollbacks],
        await backend_ends(seen["pid"], within=3.0) if check_session else None,
        None if seen["writes"] is None else sum(seen["writes"]),
        list(getattr(error, "__notes__", [])),
        closer_elapsed,
    )


@dataclass(frozen=True)
class ClosedByAclosing:
    error: BaseException | None
    elapsed: float
    controls: list[str]
    committed: list[str]


async def aclosing_cancelled(table: str, monkeypatch: Any, *, level: str) -> ClosedByAclosing:
    """The pattern the README advises: a block writes `a` and iterates a slow stream through
    `async with contextlib.aclosing(rows)`; its task is cancelled in the loop body, so `aclose()`
    runs in the cancelling task (the drain is bounded, then the transaction is broken). `level` is
    `"outermost"` or `"nested"` (the stream in a nested block with a savepoint)."""
    from asyncopation import async_atomic, observe

    lower_drain_bounds(monkeypatch)
    recorder = Recorder()
    entered = asyncio.Event()

    async def iterate() -> None:
        async with contextlib.aclosing(_rows(FIVE_SECOND_DRAIN_SQL)) as rows:
            async for _chunk in rows:
                entered.set()
                await asyncio.sleep(3600)

    async def block() -> None:
        async with async_atomic():
            await insert("a", table)
            if level == "outermost":
                await iterate()
                return
            async with async_atomic():
                await iterate()

    with observe(recorder):
        task = asyncio.create_task(block())
        await _started(entered, task)
        started = time.monotonic()
        task.cancel()
        error = await raised_by(task)
        elapsed = time.monotonic() - started
    return ClosedByAclosing(
        error, elapsed, observed_controls(recorder), await committed_names(table)
    )


# --------------------------------------------------------------------------- a raw pin()
@dataclass(frozen=True)
class PinAfterDrop:
    rollback_error: BaseException | None
    next_error: BaseException | None
    broken: bool
    committed: list[str]


async def raw_pin_after_a_rollback_with_an_open_stream(table: str) -> PinAfterDrop:
    """A raw `pin()` (no `async_atomic`): BEGIN, a write, a slow stream left open, `rollback()`,
    then one more statement in the same pin."""
    from asyncopation.connection.executor import pin

    async with pin("default") as executor:
        await executor.begin()
        await executor.execute(insert_sql(table), ("a",))
        manager = executor.stream(FIVE_SECOND_DRAIN_SQL, None, 1)
        chunks = await manager.__aenter__()
        await anext(chunks)
        rollback_error = await raised_by(executor.rollback())
        next_error = await raised_by(executor.fetch_all("SELECT 1", None))
        broken = executor.broken
    return PinAfterDrop(rollback_error, next_error, broken, await committed_names(table))


@dataclass(frozen=True)
class PinExitCancelled:
    error: BaseException | None
    elapsed: float  # from the cancellation to the end of the owner
    closer_error: BaseException | None
    closer_elapsed: float  # from the cancellation to the end of the other task's close
    committed: list[str]
    same_connection: bool
    aborts: int | None  # transport aborts on the pin's connection (MySQL / MariaDB)


async def pin_exit_cancelled_while_another_task_closes(table: str) -> PinExitCancelled:
    """A raw `pin()`: BEGIN, a write, and a slow stream held by an async generator that another
    task closes (`aclose()`, draining); the pin is left by an exception, so its exit waits for that
    close, and the owner is cancelled during that wait (the connection goes back to the pool while
    the other task still reads it)."""
    from asyncopation.connection.executor import pin

    handed_over = asyncio.Event()
    seen: dict[str, Any] = {"aborts": None}

    async def owner() -> None:
        async with pin("default") as executor:
            seen["pid"] = await backend_id(executor)
            await executor.begin()
            await executor.execute(insert_sql(table), ("a",))
            generator = _rows(FIVE_SECOND_DRAIN_SQL)
            await anext(generator)
            seen["closer"] = asyncio.create_task(generator.aclose())
            await _until_closing(executor, seen["closer"])
            raw = _wire(executor)
            if raw is not None:
                seen["aborts"] = count_aborts(raw)
            handed_over.set()
            raise ScenarioError("boom")

    task = asyncio.create_task(owner())
    await _started(handed_over, task)
    await yield_to_the_loop()  # the owner now waits in the pin exit (no I/O on the way)
    started = time.monotonic()
    task.cancel()
    error = await raised_by(task)
    elapsed = time.monotonic() - started
    closer_error = await raised_by(asyncio.wait_for(seen["closer"], 10))
    closer_elapsed = time.monotonic() - started
    same = seen["pid"] == await _next_pid()
    return PinExitCancelled(
        error,
        elapsed,
        closer_error,
        closer_elapsed,
        await committed_names(table),
        same,
        None if seen["aborts"] is None else len(seen["aborts"]),
    )


# --------------------------------------------------------------------------- no savepoint to drain
@dataclass(frozen=True)
class NoDrainExit:
    error: BaseException | None
    elapsed: float
    controls: list[str]
    committed: list[str]
    same_connection: bool


async def exit_without_a_savepoint_to_drain(table: str, *, how: str) -> NoDrainExit:
    """No ROLLBACK TO SAVEPOINT can drain the stream: `how` is `"nosp-cancel"` (a nested block
    without a savepoint leaves a slow stream open and is cancelled) or `"marked"` (the outer block
    leaves a slow stream open, then an error caught around a nested block without a savepoint marks
    the transaction, and the outer block exits normally)."""
    from asyncopation import async_atomic, observe

    recorder = Recorder()
    entered = asyncio.Event()
    seen: dict[str, Any] = {}

    async def nosp_cancel() -> None:
        async with async_atomic():
            seen["pid"] = await backend_pid()
            await insert("a", table)
            async with async_atomic(savepoint=False):
                await _leave_open(FIVE_SECOND_DRAIN_SQL)
                entered.set()
                await asyncio.sleep(3600)

    async def marked() -> None:
        async with async_atomic():
            seen["pid"] = await backend_pid()
            await insert("a", table)
            await _leave_open(
                FIVE_SECOND_DRAIN_SQL
            )  # before the mark: the gate refuses a new stream
            with contextlib.suppress(ScenarioError):
                async with async_atomic(savepoint=False):
                    raise ScenarioError("caught")
            entered.set()

    with observe(recorder):
        task = asyncio.create_task(nosp_cancel() if how == "nosp-cancel" else marked())
        await _started(entered, task)
        started = time.monotonic()
        if how == "nosp-cancel":
            task.cancel()
        error = await raised_by(task)
        elapsed = time.monotonic() - started
    same = seen["pid"] == await _next_pid()
    return NoDrainExit(
        error, elapsed, observed_controls(recorder), await committed_names(table), same
    )


# --------------------------------------------------------------------------- a quiet drain cut short
@dataclass(frozen=True)
class QuietDrainCut:
    error: BaseException | None
    notes: list[str]
    body_error: BaseException | None  # what the handled stream body raised, as the block saw it
    next_error: BaseException | None  # the block's next statement after the stream
    controls: list[str]
    committed: list[str]  # of the block's own names: `a`, `b` and `c`
    same_connection: bool
    waiter_error: BaseException | None  # the other session's (None without one)
    waiter_rows: list[tuple[Any, ...]] | None  # what the other session's request read
    autocommit: int | None  # the block session's `@@autocommit` just before the stream
    # whether the server had a transaction open for the block's session just before the stream
    # (`information_schema.innodb_trx`; none right after DDL until a statement touches a table)
    server_transaction: bool | None
    lock_waited: bool  # the block's session waited for a row lock during the drain
    elapsed: float  # of the block, in seconds


# 1 while the server has a transaction open for this session (MySQL and MariaDB)
_SERVER_TRANSACTION_SQL = (
    "SELECT COUNT(*) FROM information_schema.innodb_trx WHERE trx_mysql_thread_id = CONNECTION_ID()"
)


async def _ddl(table: str) -> None:
    """DDL inside the block: the server commits the transaction implicitly, so the driver goes on
    with `SET autocommit = 0` (ADR-0003, `_resume_transaction`)."""
    await current().execute(f"CREATE TABLE {table}_ddl (id INT)", None)
    await current().execute(f"DROP TABLE {table}_ddl", None)


async def quiet_drain_cut_by_the_server(
    table: str,
    *,
    ending: str,
    after_ddl: bool,
    c_after_the_stream: bool = False,
    waiter_sql: str | None = None,
) -> QuietDrainCut:
    """MySQL / MariaDB. A block writes `a` (and with `after_ddl` runs DDL, which commits `a`, then
    writes `c`), streams six slow rows and leaves the stream by a body error it handles, so the
    close drains quietly; the server ends that drain with an error; the block then writes `b` and
    exits normally. `ending` is `"deadlock"` (`SELECT ... FOR UPDATE`; another session holds the
    sixth row, and once the block's session waits for it the other session asks for the first:
    the server rolls the block's whole transaction back, 1213 - the other session has more work
    to lose), `"time-limit"` (`max_execution_time` / `max_statement_time` cuts the statement) or
    `"lock-wait-limit"` (`SELECT ... FOR UPDATE` under a time limit longer than the first five
    rows take: the drain waits for the sixth row, which the other session holds, until the limit
    cuts that wait). `c_after_the_stream` writes `c` after the stream instead, so that the stream
    is the first statement that touches a table after the DDL: the server's status flag still
    says "not in a transaction" while the driver knows one is on. `waiter_sql` replaces the other
    session's request for the first row (a failing one checks that the scenario raises its error
    instead of timing out)."""
    from asyncopation import async_atomic, observe
    from tests.support.mysql_env import poll_server, second_session, waits_for_a_row_lock

    names = [f"k{n}" for n in range(1, 7)]
    for name in names:
        await sync_sql(insert_sql(table), (name,))
    qualified = f"`{(await sync_sql('SELECT DATABASE()'))[0][0]}`.{table}"
    recorder = Recorder()
    seen: dict[str, Any] = {
        "body": None,
        "next": None,
        "waiter": None,
        "other": None,
        "pid": None,
        "autocommit": None,
        "server_transaction": None,
        "lock_watch": None,
    }
    rows_sql = f"SELECT name, REPEAT('x', 40000), SLEEP(0.15) FROM {table} WHERE name BETWEEN 'k1' AND 'k6' ORDER BY name"
    stream_sql = {
        "deadlock": rows_sql + " FOR UPDATE",
        "time-limit": interrupted_sql(rows_sql, 0.4),
        # five rows take 0.75 s: the limit ends the wait for the sixth row's lock
        "lock-wait-limit": interrupted_sql(rows_sql + " FOR UPDATE", 2.0),
    }[ending]

    async def on_other(sql: str) -> Any:
        async with seen["other"].cursor() as cursor:
            await cursor.execute(sql)
            return await cursor.fetchall()

    async def release_the_rows() -> None:
        """A failed wait: end the other session's transaction before the body's error makes the
        stream drain, which would otherwise wait for the sixth row until the scenario times out."""
        waiter = seen["waiter"]
        if waiter is not None and not waiter.done():
            waiter.cancel()  # asyncmy closes its connection: the server ends that transaction
            await asyncio.wait([waiter])
        await raised_by(on_other("ROLLBACK"))

    async def deadlock(block_pid: int) -> None:
        async def block_waits() -> bool:  # for the sixth row, which the other session holds
            return await waits_for_a_row_lock(block_pid)

        async def deadlocked() -> bool:  # the server chose the block's transaction as the victim
            return not await waits_for_a_row_lock(block_pid)

        try:
            await poll_server(block_waits, within=10.0)
            seen["waiter"] = asyncio.create_task(
                on_other(waiter_sql or f"SELECT name FROM {qualified} WHERE name = 'k1' FOR UPDATE")
            )
            # a waiter that failed before asking for the row is raised here, not a bare timeout
            await wait_while_running(seen["waiter"], deadlocked, within=10.0, poll=poll_server)
        except BaseException:
            await release_the_rows()
            raise

    async def block() -> None:
        async with async_atomic():
            seen["pid"] = await backend_pid()
            await insert("a", table)
            if after_ddl:
                await _ddl(table)
                if not c_after_the_stream:
                    await insert("c", table)
            seen["autocommit"] = (await current().fetch_all("SELECT @@autocommit", None))[0][0]
            seen["server_transaction"] = bool(
                (await current().fetch_all(_SERVER_TRANSACTION_SQL, None))[0][0]
            )
            try:
                async with current().stream(stream_sql, None, 1) as chunks:
                    await anext(chunks)  # k1 is the block's now
                    if ending == "deadlock":
                        await deadlock(seen["pid"])
                    if ending == "lock-wait-limit":
                        seen["lock_watch"] = asyncio.create_task(
                            poll_server(partial(waits_for_a_row_lock, seen["pid"]), within=10.0)
                        )
                    raise ScenarioError("handled")
            except ScenarioError as body:
                seen["body"] = body
            seen["next"] = await raised_by(insert("b", table))
            if c_after_the_stream:
                await insert("c", table)

    try:
        seen["other"] = await second_session()
        await on_other("BEGIN")
        await on_other(f"SELECT name FROM {qualified} WHERE name = 'k6' FOR UPDATE")
        for n in range(40):  # more work than the block's: the server picks the block as victim
            await on_other(f"INSERT INTO {qualified} (name) VALUES ('w{n:02d}')")
        started = time.monotonic()
        with observe(recorder):
            error = await raised_by(asyncio.wait_for(block(), 30))
        elapsed = time.monotonic() - started
        watch = seen["lock_watch"]
        lock_waited = watch is not None and await raised_by(watch) is None
        waiter = seen["waiter"]
        waiter_error = None if waiter is None else await raised_by(asyncio.wait_for(waiter, 10))
        waiter_rows = None if waiter_error is not None or waiter is None else list(waiter.result())
    finally:
        other = seen["other"]
        if other is not None:
            await raised_by(on_other("ROLLBACK"))
            await raised_by(other.ensure_closed())
        await sync_sql(f"DELETE FROM {table} WHERE name BETWEEN 'k1' AND 'k6'")
        await sync_sql(f"DROP TABLE IF EXISTS {table}_ddl")  # a block that died between the two
    committed = [name for name in await committed_names(table) if name in ("a", "b", "c")]
    same = seen["pid"] == await _next_pid()
    return QuietDrainCut(
        error,
        list(getattr(error, "__notes__", [])),
        seen["body"],
        seen["next"],
        observed_controls(recorder),
        committed,
        same,
        waiter_error,
        waiter_rows,
        seen["autocommit"],
        seen["server_transaction"],
        lock_waited,
        elapsed,
    )

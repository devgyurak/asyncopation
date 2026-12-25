"""Executor scenarios under `capture_queries()` / `assert_num_queries()`, on the gated recording
drivers (`execenv`, aliases `default` and `other`).

Every function only runs and captures; the tests assert. The capture under test is entered either
with `with` or with `async with` (`form`), both forms of ADR-0005 Decision 7 (amended, #9).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

from asyncopation.connection import intercept, observe
from asyncopation.testing import (
    CapturedQuery,
    QueryCapture,
    assert_num_queries,
    capture_queries,
)
from tests.support.executors.fakes import ExecEnv, LostConnection
from tests.support.executors.ops import call, call_with, raised_by, yield_once
from tests.support.executors.scenarios import ALIAS, executor_module
from tests.support.hooks.events import Recorder, hooks

FORMS = ["with", "async with"]
SELECT = "SELECT 1"
UPDATE = "UPDATE t SET x = 1"


class Boom(Exception):
    """The error a scenario makes the driver (or the block) raise."""


class Stop(BaseException):
    """What an observer raises in `query_started` to stop a call before the driver."""


@contextlib.asynccontextmanager
async def entered(capture: QueryCapture, form: str) -> AsyncGenerator[QueryCapture]:
    """Enter `capture` with `with` or with `async with`."""
    if form == "with":
        with capture as inside:
            yield inside
    else:
        async with capture as inside:
            yield inside


@dataclass(frozen=True)
class Run:
    """A finished capture, what its block raised, what `with ... as` bound and the scoped
    observers of the task once the block exited."""

    capture: QueryCapture
    error: BaseException | None = None
    bound: Any = None
    observers_inside: tuple[Any, ...] = ()
    """The task's scoped observers inside the block (`run_in` only)."""
    observers_after: tuple[Any, ...] | None = None
    """The same once the block exited (`run_in` only)."""

    @property
    def sqls(self) -> list[str]:
        return sqls_of(self.capture)


def scoped_observers() -> tuple[Any, ...]:
    """The scoped observer registrations of the current Context (`observe()` blocks still open)."""
    return hooks()._scoped.get()


async def run_in(capture: QueryCapture, form: str, body: Callable[[], Awaitable[Any]]) -> Run:
    """Run `body()` inside `capture`; an exception leaving the block is returned, not raised."""
    bound: list[Any] = []
    observers: list[tuple[Any, ...]] = []
    try:
        async with entered(capture, form) as inside:
            bound.append(inside)
            observers.append(scoped_observers())
            await body()
    except BaseException as exc:
        inside_observers = observers[0] if observers else ()
        return Run(capture, exc, bound[0] if bound else None, inside_observers, scoped_observers())
    return Run(capture, None, bound[0], observers[0], scoped_observers())


def unfinished(capture: Iterable[CapturedQuery]) -> list[str]:
    """The SQL of the captured queries without a finish (`time is None`)."""
    return [query.sql for query in capture if query.time is None]


def sqls_of(capture: Iterable[CapturedQuery]) -> list[str]:
    return [query.sql for query in capture]


def rowcounts_of(capture: Iterable[CapturedQuery]) -> list[int | None]:
    return [query.rowcount for query in capture]


def field_names(cls: Any) -> list[str]:
    return [field.name for field in dataclasses.fields(cls)]


def misuse(function: Any, *args: Any, **kwargs: Any) -> Any:
    """Call `function` with arguments its signature refuses (untyped, for the type checker)."""
    return function(*args, **kwargs)


def assign(target: Any, name: str, value: Any) -> None:
    """`target.<name> = value` on an object the type checker knows to be read-only."""
    setattr(target, name, value)


def borrowed(alias: str = ALIAS) -> Any:
    return executor_module().BorrowedExecutor(alias)


# -- counting rules ----------------------------------------------------------------------------
async def one_statement(op: str, form: str = "with", *, pinned: bool = False) -> Run:
    """One `fetch_all` / `execute` / `execute_many` / `stream` (by name) inside the capture."""

    async def body() -> None:
        if pinned:
            async with executor_module().pin(ALIAS) as executor:
                await call(executor, op)
        else:
            await call(borrowed(), op)

    return await run_in(capture_queries(), form, body)


TRANSACTION_SCRIPTS: dict[str, list[str]] = {  # every script ends the transaction it began
    "commit": [
        "begin",
        "fetch_all",
        "savepoint",
        "execute",
        "release_savepoint",
        "commit",
    ],
    "rollback": [
        "begin",
        "savepoint",
        "execute",
        "rollback_to_savepoint",
        "release_savepoint",
        "rollback",
    ],
}


async def transaction_script(name: str, form: str = "with") -> Run:
    """A pinned transaction (`TRANSACTION_SCRIPTS[name]`) run entirely inside the capture."""

    async def body() -> None:
        async with executor_module().pin(ALIAS) as executor:
            for op in TRANSACTION_SCRIPTS[name]:
                await call(executor, op)

    return await run_in(capture_queries(), form, body)


async def two_transactions(form: str = "with") -> Run:
    """Two pinned transactions (`TRANSACTION_SCRIPTS["commit"]`) one after the other inside the
    capture: the second one's calls carry the same SQL objects (`BEGIN`, ...) as the first's."""

    async def body() -> None:
        for _ in range(2):
            async with executor_module().pin(ALIAS) as executor:
                for op in TRANSACTION_SCRIPTS["commit"]:
                    await call(executor, op)

    return await run_in(capture_queries(), form, body)


async def on_both_aliases(using: str) -> Run:
    """One `SELECT 1` on `default` and one `UPDATE` on `other`, captured for `using`."""

    async def body() -> None:
        await call(borrowed("default"), "fetch_all")
        await call(borrowed("other"), "execute")

    return await run_in(capture_queries(using=using), "with", body)


async def with_params(*, params: bool) -> Run:
    async def body() -> None:
        await call_with(borrowed(), "fetch_all", "SELECT %s", (7,))

    return await run_in(capture_queries(params=params), "with", body)


async def failing_call(env: ExecEnv, op: str = "fetch_all") -> Run:
    """The driver raises `Boom` for the only call of the block: a borrowed `fetch_all`, or a
    `begin` on a pinned connection."""
    if op == "begin":
        env.default.fail_next("begin", Boom("the call failed"))
    else:
        env.default.queue(Boom("the call failed"))

    async def body() -> None:
        if op == "begin":
            async with executor_module().pin(ALIAS) as executor:
                await executor.begin()
        else:
            await call(borrowed(), op)

    return await run_in(capture_queries(), "with", body)


async def suppressed_statement() -> Run:
    """An interceptor answers the statement with two rows without calling `execute`."""

    async def answer(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        return [(1,), (2,)]

    async def body() -> None:
        with intercept(answer):
            await call(borrowed(), "fetch_all")

    return await run_in(capture_queries(), "with", body)


async def stopped_by_an_observer(op: str = "fetch_all") -> Run:
    """An observer registered before the capture raises `Stop` in `query_started` of the only
    call: a borrowed `fetch_all`, or a `begin` on a pinned connection."""

    def stop(event: Any) -> None:
        if event.name == "query_started":
            raise Stop

    async def body() -> None:
        if op == "begin":
            async with executor_module().pin(ALIAS) as executor:
                await executor.begin()
        else:
            await call(borrowed(), op)

    with observe(stop):
        return await run_in(capture_queries(), "with", body)


# -- streams -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class StreamRun:
    capture: QueryCapture
    time_at_exit: float | None
    rowcount_at_exit: int | None


async def stream_closed(where: str, form: str = "with") -> StreamRun:
    """Open a stream inside the capture, read one chunk, and close it inside the block
    (`where="inside"`) or only after the block exited (`where="after"`)."""
    capture = capture_queries()
    manager = borrowed().stream(SELECT, None, 10)
    async with entered(capture, form):
        chunks = await manager.__aenter__()
        await anext(chunks)
        if where == "inside":
            await manager.__aexit__(None, None, None)
    at_exit = capture[0]
    if where == "after":
        await manager.__aexit__(None, None, None)
    return StreamRun(capture, at_exit.time, at_exit.rowcount)


async def stream_open_when_the_block_raised(form: str = "with") -> StreamRun:
    """Open a stream inside the capture, read one chunk, raise `Boom` out of the block, then close
    the stream."""
    capture = capture_queries()
    manager = borrowed().stream(SELECT, None, 10)
    try:
        async with entered(capture, form):
            chunks = await manager.__aenter__()
            await anext(chunks)
            raise Boom("the block failed")
    except Boom:
        pass
    await manager.__aexit__(None, None, None)
    return StreamRun(capture, capture[0].time, capture[0].rowcount)


async def cancelled_statement(env: ExecEnv, *, pinned: bool) -> Run:
    """A task runs one `fetch_all` inside the capture and is cancelled while the driver holds it."""
    capture = capture_queries()
    hold = env.default.hold_statements()

    async def run() -> None:
        with capture:
            if pinned:
                async with executor_module().pin(ALIAS) as executor:
                    await call(executor, "fetch_all")
            else:
                await call(borrowed(), "fetch_all")

    task = asyncio.create_task(run())
    await hold.wait_entered(1)
    task.cancel()
    error = await raised_by(task)
    env.default.hold = None
    return Run(capture, error)


# -- scope -------------------------------------------------------------------------------------
@dataclass(frozen=True)
class GatherRun:
    parent: QueryCapture
    child: QueryCapture


async def gathered() -> GatherRun:
    """A parent capture around one statement and a `gather` of two children: the first child
    runs one statement inside its own capture, the second runs two without one."""
    parent = capture_queries()
    child = capture_queries()

    async def first() -> None:
        with child:
            await call(borrowed(), "fetch_all")

    async def second() -> None:
        await call(borrowed(), "execute")
        await call(borrowed(), "execute")

    with parent:
        await call(borrowed(), "fetch_all")
        await asyncio.gather(first(), second())
    return GatherRun(parent, child)


async def sibling_capture() -> QueryCapture:
    """A capture inside one `gather` child while its sibling runs two statements."""
    capture = capture_queries()

    async def captured() -> None:
        with capture:
            await yield_once()
            await call(borrowed(), "fetch_all")
            await yield_once()

    async def sibling() -> None:
        await call(borrowed(), "execute")
        await call(borrowed(), "execute")

    await asyncio.gather(captured(), sibling())
    return capture


async def parent_while_the_child_captures() -> QueryCapture:
    """A child task opens a capture and waits; meanwhile its parent runs one statement; then the
    child runs its own statement and exits the capture."""
    capture = capture_queries()
    opened, go_on = asyncio.Event(), asyncio.Event()

    async def child() -> None:
        with capture:
            opened.set()
            await go_on.wait()
            await call(borrowed(), "fetch_all")

    task = asyncio.create_task(child())
    await opened.wait()
    await call(borrowed(), "execute")
    go_on.set()
    await task
    return capture


async def outside_then_inside() -> QueryCapture:
    """A statement before the capture, one inside it and one after it."""
    capture = capture_queries()
    await call(borrowed(), "fetch_all")
    with capture:
        await call(borrowed(), "execute")
    await call(borrowed(), "fetch_all")
    return capture


# -- lifetime ----------------------------------------------------------------------------------
async def entered_twice(first: str, second: str, *, nested: bool = False) -> BaseException | None:
    """Enter one capture with `first`, then again with `second`: after exiting it, or while it is
    still entered (`nested`)."""
    capture = capture_queries()
    try:
        async with entered(capture, first):
            if nested:
                async with entered(capture, second):
                    pass
        if not nested:
            async with entered(capture, second):
                pass
    except BaseException as exc:
        return exc
    return None


async def nested() -> tuple[QueryCapture, QueryCapture]:
    """An outer capture around one statement and an inner capture around a second one."""
    outer, inner = capture_queries(), capture_queries()
    with outer:
        await call(borrowed(), "fetch_all")
        with inner:
            await call(borrowed(), "execute")
    return outer, inner


async def failing_block(form: str = "with") -> Run:
    """The block runs one statement, then raises `Boom`."""

    async def body() -> None:
        await call(borrowed(), "fetch_all")
        raise Boom("the block failed")

    return await run_in(capture_queries(), form, body)


async def after_the_block(form: str = "with", *, raised: bool = False) -> tuple[QueryCapture, int]:
    """The count at exit, and the capture after one more statement in the same task; the block
    raises `Boom` after its statement when `raised`."""
    capture = capture_queries()
    try:
        async with entered(capture, form):
            await call(borrowed(), "fetch_all")
            if raised:
                raise Boom("the block failed")
    except Boom:
        pass
    at_exit = len(capture)
    await call(borrowed(), "fetch_all")
    return capture, at_exit


async def live_count() -> int:
    """`len()` read inside the block, after its first statement."""
    capture = capture_queries()
    with capture:
        await call(borrowed(), "fetch_all")
        inside = len(capture)
        await call(borrowed(), "execute")
    return inside


# -- assert_num_queries ------------------------------------------------------------------------
async def asserted(expected: int, statements: list[str], form: str = "with") -> Run:
    """`assert_num_queries(expected)` around the statements (by name, borrowed)."""

    async def body() -> None:
        for op in statements:
            await call(borrowed(), op)

    return await run_in(assert_num_queries(expected), form, body)


async def asserted_on(using: str, expected: int) -> Run:
    """`assert_num_queries(expected, using=using)` around one statement on `default` and two on
    `other`."""

    async def body() -> None:
        await call(borrowed("default"), "fetch_all")
        await call(borrowed("other"), "execute")
        await call(borrowed("other"), "execute")

    return await run_in(assert_num_queries(expected, using=using), "with", body)


async def asserted_failing_block(expected: int, form: str = "with") -> Run:
    async def body() -> None:
        await call(borrowed(), "fetch_all")
        raise Boom("the block failed")

    return await run_in(assert_num_queries(expected), form, body)


ENDINGS = ["captured", "block-raised", "asserted", "assertion-failed", "assertion-block-raised"]


async def ended(ending: str, form: str) -> Run:
    """A capture block with one of the `ENDINGS`: a `capture_queries()` block that returned or
    raised, an `assert_num_queries()` block that passed, failed its count or raised."""
    runs: dict[str, Callable[[], Awaitable[Run]]] = {
        "captured": lambda: one_statement("fetch_all", form),
        "block-raised": lambda: failing_block(form),
        "asserted": lambda: asserted(1, ["fetch_all"], form),
        "assertion-failed": lambda: asserted(1, ["fetch_all", "execute"], form),
        "assertion-block-raised": lambda: asserted_failing_block(1, form),
    }
    return await runs[ending]()


# -- matching finished events ------------------------------------------------------------------
@dataclass(frozen=True)
class EventPair:
    started: Any
    finished: Any


async def event_pair(*, params: bool) -> EventPair:
    """The started and finished events of one borrowed `fetch_all` with parameters."""
    recorder = Recorder()
    with observe(recorder, params=params):
        await call_with(borrowed(), "fetch_all", "SELECT %s", (7,))
    return EventPair(recorder.only_started, recorder.only_finished)


async def released_together(env: ExecEnv) -> QueryCapture:
    """Three borrowed `SELECT 1` wait at the driver together and go on in start order, reading
    one, two and three rows: each finishes before the next one goes on."""
    env.default.queue([(1,)], [(1,), (2,)], [(1,), (2,), (3,)])
    capture = capture_queries()
    with capture:
        hold = env.default.hold_statements()
        tasks = [asyncio.create_task(call(borrowed(), "fetch_all")) for _ in range(3)]
        await hold.wait_entered(3)
        env.default.hold = None
        hold.release()
        await asyncio.gather(*tasks)
    return capture


async def overlapping(env: ExecEnv) -> QueryCapture:
    """Two borrowed `SELECT 1` with the same SQL object overlap: the first starts and waits at the
    driver, the second runs to the end (it takes the queued three rows), then the first goes on
    (one row)."""
    env.default.queue([(1,), (2,), (3,)], [(1,)])
    capture = capture_queries()
    with capture:
        hold = env.default.hold_statements()
        first = asyncio.create_task(call(borrowed(), "fetch_all"))
        await hold.wait_entered(1)
        env.default.hold = None
        await call(borrowed(), "fetch_all")
        hold.release()
        await first
    return capture


# -- pinned calls share the `queue_time` object `0.0` ------------------------------------------
PARAM_SQL = "SELECT %s"
FIRST_PARAMS = (1,)
SECOND_PARAMS = (2,)
INSERT = "INSERT INTO t VALUES (%s)"
BATCH = [(1,), (2,)]


async def pinned_siblings_overlapping(
    env: ExecEnv,
    first: Callable[[Any], Awaitable[Any]],
    second: Callable[[Any], Awaitable[Any]],
    *,
    params: bool = False,
) -> Run:
    """Two sibling tasks, each on its own pinned connection (their calls share the `queue_time`
    object `0.0`), overlap inside the capture: the first starts `first(executor)` and waits at the
    driver, the second runs `second(executor)` to the end (it takes the queued three rows), then
    the first goes on (one row). They finish in reverse start order."""
    env.default.queue([(1,), (2,), (3,)], [(1,)])

    async def pinned(work: Callable[[Any], Awaitable[Any]]) -> None:
        async with executor_module().pin(ALIAS) as executor:
            await work(executor)

    async def body() -> None:
        hold = env.default.hold_statements()
        first_task = asyncio.create_task(pinned(first))
        await hold.wait_entered(1)
        env.default.hold = None
        await asyncio.create_task(pinned(second))
        hold.release()
        await first_task

    return await run_in(capture_queries(params=params), "with", body)


async def pinned_siblings_with_different_sql(env: ExecEnv) -> Run:
    """`SELECT 1` (first, waits) and `UPDATE t SET x = 1` (second): only the SQL differs."""
    return await pinned_siblings_overlapping(
        env,
        lambda executor: call(executor, "fetch_all"),
        lambda executor: call(executor, "execute"),
    )


async def pinned_siblings_with_different_params(env: ExecEnv) -> Run:
    """The same `SELECT %s` object with `FIRST_PARAMS` (first, waits) and `SECOND_PARAMS`
    (second), parameters captured: only the params objects differ."""
    return await pinned_siblings_overlapping(
        env,
        lambda executor: call_with(executor, "fetch_all", PARAM_SQL, FIRST_PARAMS),
        lambda executor: call_with(executor, "fetch_all", PARAM_SQL, SECOND_PARAMS),
        params=True,
    )


async def pinned_siblings_execute_and_execute_many(env: ExecEnv) -> Run:
    """The same `INSERT` object as an `execute` without parameters (first, waits) and an
    `execute_many` (second), parameters not captured (both events carry `None`): only `many`
    differs."""
    return await pinned_siblings_overlapping(
        env,
        lambda executor: call_with(executor, "execute", INSERT, None),
        lambda executor: call_with(executor, "execute_many", INSERT, BATCH),
    )


@dataclass(frozen=True)
class ObservedRun:
    run: Run
    finished: Any
    """The `query_finished` event a separate observer recorded."""


async def observed_alongside() -> ObservedRun:
    """One borrowed `SELECT 1` inside the capture, also recorded by a separate observer."""
    recorder = Recorder()

    async def body() -> None:
        await call(borrowed(), "fetch_all")

    with observe(recorder):
        run = await run_in(capture_queries(), "with", body)
    return ObservedRun(run, recorder.only_finished)


# -- async_atomic ------------------------------------------------------------------------------
async def cancelled_in_atomic(env: ExecEnv) -> Run:
    """A task runs `async_atomic()` around one `SELECT 1` inside the capture and is cancelled
    while the driver holds the statement."""
    from asyncopation.transaction import async_atomic

    capture = capture_queries()
    hold = env.default.hold_statements()

    async def run() -> None:
        with capture:
            async with async_atomic():
                await executor_module().current_executor(ALIAS).fetch_all(SELECT, None)

    task = asyncio.create_task(run())
    await hold.wait_entered(1)
    task.cancel()
    error = await raised_by(task)
    env.default.hold = None
    return Run(capture, error)


@dataclass(frozen=True)
class LostRun:
    """A capture around an `async_atomic()` block whose statement lost the connection, and the
    error of a later call in the same block."""

    run: Run
    later_error: str | None


async def lost_connection_in_atomic(env: ExecEnv) -> LostRun:
    """Inside the capture, `async_atomic()` runs one `SELECT 1` that loses the connection (caught),
    then a second `SELECT 1` in the same block."""
    from django.db.transaction import TransactionManagementError

    from asyncopation.transaction import async_atomic

    env.default.disconnect_errors = (LostConnection,)
    env.default.queue(LostConnection())
    later: list[str] = []

    async def body() -> None:
        async with async_atomic():
            executor = executor_module().current_executor(ALIAS)
            with contextlib.suppress(LostConnection):
                await executor.fetch_all(SELECT, None)
            try:
                await executor.fetch_all(SELECT, None)
            except TransactionManagementError as exc:
                later.append(type(exc).__name__)

    run = await run_in(capture_queries(), "with", body)
    return LostRun(run, later[0] if later else None)


# -- settings ----------------------------------------------------------------------------------
def unconfigured_settings(monkeypatch: Any) -> None:
    """Make `django.conf.settings.configured` false for the rest of the test, and reading
    `settings.DATABASES` an error (unconfigured settings would import the settings module)."""
    from django.conf import LazySettings, settings

    original = LazySettings.__getattr__

    def guarded(self: Any, name: str) -> Any:
        if name == "DATABASES":
            raise AssertionError("settings.DATABASES read while settings are not configured")
        return original(self, name)

    monkeypatch.setattr(LazySettings, "configured", property(lambda self: False))
    monkeypatch.delitem(settings.__dict__, "DATABASES", raising=False)  # LazySettings' cache
    monkeypatch.setattr(LazySettings, "__getattr__", guarded)

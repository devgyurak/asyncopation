"""Scenarios of ``async_atomic`` over the gated recording drivers of ``execenv`` (ADR-0011).

Every function here only *observes* and returns an outcome; the tests assert. Exceptions are
captured with ``unit_script.raised_by``, which lets a ``NotImplementedError`` through so that an
unimplemented interface fails the test instead of becoming an observed outcome.
"""

from __future__ import annotations

import asyncio
import gc
import types
import weakref
from collections import Counter
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any, cast

import pytest

from asyncopation.connection import registry
from asyncopation.connection.executor import PinnedExecutor, current_executor, pin
from asyncopation.transaction import async_atomic, on_commit
from tests.support.aio import wait_until
from tests.support.engine.runs import Interrupt
from tests.support.executors.fakes import ExecEnv
from tests.support.executors.ops import in_child_task, in_gather_child
from tests.support.executors.scenarios import call_current
from tests.support.transaction.unit_script import raised_by

ALIAS = "default"
SELECT = "SELECT 1"


# -- small pieces ----------------------------------------------------------------------------
async def enter_and_exit(block: Any) -> None:
    async with block:
        pass


async def raise_inside(block: Any, error: BaseException) -> None:
    async with block:
        raise error


async def mark_transaction(cause: BaseException) -> None:
    """Inside an open block: a nested block without a savepoint fails with ``cause`` and the error is
    caught, so the transaction is marked for rollback with ``rollback_exc = cause``."""
    await raised_by(raise_inside(async_atomic(savepoint=False), cause))


def logged(env: ExecEnv, alias: str = ALIAS) -> list[tuple[str, str | None]]:
    """``(kind, sql)`` of every call the driver of ``alias`` logged (a sid is the ``sql``)."""
    return [(statement.kind, statement.sql) for statement in env.drivers[alias].statements]


def kinds(env: ExecEnv, alias: str = ALIAS) -> list[str]:
    return [statement.kind for statement in env.drivers[alias].statements]


def notes_of(error: BaseException | None) -> tuple[str, ...]:
    return tuple(getattr(error, "__notes__", ()))


def fail_next_control(env: ExecEnv, error: BaseException, alias: str = ALIAS) -> None:
    """The next transaction-control call on ``alias`` raises ``error`` before reaching the
    recording connection; later calls pass."""
    driver = env.drivers[alias]

    async def gate() -> None:
        driver.control_during = None
        raise error

    driver.control_during = gate


def raised_inside_pin(error: BaseException | None) -> bool:
    """Whether ``error`` propagated through the ``pin()`` generator (it was raised while the pin
    was still entered) - a D3 error of an outermost block must be raised after the pin exited."""
    from asyncopation.connection import executor

    decorated: Any = executor.pin  # an asynccontextmanager: the generator function is __wrapped__
    code = decorated.__wrapped__.__code__
    tb: types.TracebackType | None = error.__traceback__ if error is not None else None
    while tb is not None:
        if tb.tb_frame.f_code is code:
            return True
        tb = tb.tb_next
    return False


# -- control sequences ------------------------------------------------------------------------
async def nested_twice_in_one_block() -> None:
    async with async_atomic():
        await enter_and_exit(async_atomic())
        await enter_and_exit(async_atomic())


async def caught_nested_failure() -> None:
    """An outer block that catches the exception of a nested block (with a savepoint)."""
    async with async_atomic():
        await raised_by(raise_inside(async_atomic(), ValueError("inner failed")))


async def block_inside_a_raw_pin() -> None:
    async with pin(ALIAS):
        await enter_and_exit(async_atomic())


@dataclass(frozen=True)
class Slot:
    inside: Any
    nested_inside: Any
    after: Any
    pinned_inside: bool
    pinned_after: bool


async def transaction_slot() -> Slot:
    """``executor.transaction`` inside the outermost block, inside a nested one and after."""
    async with async_atomic():
        executor: Any = current_executor(ALIAS)
        inside = executor.transaction
        async with async_atomic():
            nested_inside = executor.transaction
    return Slot(
        inside, nested_inside, executor.transaction, executor.pinned, current_executor(ALIAS).pinned
    )


@dataclass(frozen=True)
class Durable:
    error: BaseException | None
    depth: int
    kinds: list[str]


async def durable_inside_a_block(env: ExecEnv) -> Durable:
    async with async_atomic():
        executor: Any = current_executor(ALIAS)
        error = await raised_by(enter_and_exit(async_atomic(durable=True)))
        return Durable(error, executor.depth, kinds(env))


# -- concurrency and records ------------------------------------------------------------------
@dataclass(frozen=True)
class Concurrent:
    borrows: int
    kinds: dict[str, int]
    errors: list[BaseException]


async def _gathered(env: ExecEnv, count: int, work: Callable[[], Awaitable[Any]]) -> Concurrent:
    """Run ``count`` calls of ``work`` concurrently; each holds its statement until all of them
    stand at the gate, so they are in flight at the same time."""
    hold = env.default.hold_statements()
    gathered = asyncio.gather(*(work() for _ in range(count)), return_exceptions=True)
    waiting = asyncio.ensure_future(hold.wait_entered(count))
    await asyncio.wait([waiting, gathered], return_when=asyncio.FIRST_COMPLETED)
    hold.release()
    waiting.cancel()
    results = await gathered
    env.default.hold = None
    errors = [result for result in results if isinstance(result, BaseException)]
    unimplemented = [error for error in errors if isinstance(error, NotImplementedError)]
    if unimplemented:
        raise unimplemented[0]
    return Concurrent(env.default.borrows, dict(Counter(kinds(env))), errors)


async def gathered_decorated_calls(env: ExecEnv, count: int) -> Concurrent:
    @async_atomic
    async def work() -> Any:
        return await current_executor(ALIAS).fetch_all(SELECT, None)

    return await _gathered(env, count, work)


async def gathered_shared_instance(env: ExecEnv, count: int) -> Concurrent:
    block = async_atomic()

    async def work() -> Any:
        async with block:
            return await current_executor(ALIAS).fetch_all(SELECT, None)

    return await _gathered(env, count, work)


async def shared_instance_nested_in_one_task() -> None:
    block = async_atomic()
    async with block, block:
        pass


@dataclass(frozen=True)
class ForeignExit:
    error: BaseException | None
    in_flight: int
    released: list[bool]
    kinds: list[str]
    exit_result: Any = None


async def exit_in_another_task(env: ExecEnv) -> ForeignExit:
    """Enter a block here and exit it (normally) in a child task, which has no record of its own:
    the only open record is used, so the COMMIT is refused by the owner check."""
    block = async_atomic()
    await block.__aenter__()
    error = await in_child_task(raised_by(block.__aexit__(None, None, None)))
    return ForeignExit(error, registry.in_flight(ALIAS), env.default.released, kinds(env))


async def exit_with_an_exception_in_another_task(env: ExecEnv) -> tuple[Any, BaseException]:
    """Like ``exit_in_another_task``, with the block's exception: the refused ROLLBACK becomes a
    note on it. Returns what ``__aexit__`` returned (or raised) and the block's exception."""
    block = async_atomic()
    block_error = ValueError("block failed")
    await block.__aenter__()

    async def exit_there() -> Any:
        try:
            return await block.__aexit__(ValueError, block_error, block_error.__traceback__)
        except NotImplementedError:
            raise
        except BaseException as exc:
            return exc

    returned = await in_child_task(exit_there())
    return returned, block_error


async def ambiguous_exit_in_another_task(env: ExecEnv) -> tuple[BaseException | None, list[str]]:
    """Two open records of one instance (nested in this task), exited from a child task: refused
    with ``RuntimeError``; the owner then exits both normally."""
    block = async_atomic()
    await block.__aenter__()
    await block.__aenter__()
    error = await in_child_task(raised_by(block.__aexit__(None, None, None)))
    await block.__aexit__(None, None, None)
    await block.__aexit__(None, None, None)
    return error, kinds(env)


# -- D3: a marked or broken block that exits without an exception ----------------------------
@dataclass(frozen=True)
class MarkedExit:
    error: BaseException | None
    cause: BaseException
    kinds: list[str]
    in_flight: int
    released: list[bool]
    inside_pin: bool


async def outermost_marked_exit(env: ExecEnv) -> MarkedExit:
    cause = ValueError("inner failed")

    async def body() -> None:
        async with async_atomic():
            await mark_transaction(cause)

    error = await raised_by(body())
    return MarkedExit(
        error,
        cause,
        kinds(env),
        registry.in_flight(ALIAS),
        env.default.released,
        raised_inside_pin(error),
    )


@dataclass(frozen=True)
class NestedMarked:
    error: BaseException | None
    cause: BaseException
    after: BaseException | None
    """What the next statement of the outer block raised (``None``: the transaction is healthy)."""
    outer_error: BaseException | None
    logged: list[tuple[str, str | None]]


async def nested_marked_exit(env: ExecEnv) -> NestedMarked:
    """outer { middle (savepoint) { inner (no savepoint) fails, caught } exits normally }."""
    cause = ValueError("inner failed")
    seen: list[BaseException | None] = []

    async def middle() -> None:
        async with async_atomic():
            await mark_transaction(cause)

    async def outer() -> None:
        async with async_atomic():
            seen.append(await raised_by(middle()))
            seen.append(await raised_by(current_executor(ALIAS).fetch_all(SELECT, None)))

    outer_error = await raised_by(outer())
    return NestedMarked(seen[0], cause, seen[1], outer_error, logged(env))


async def nested_marked_exit_without_savepoint(env: ExecEnv) -> NestedMarked:
    """outer { middle (no savepoint) { inner (no savepoint) fails, caught } exits normally }: the
    middle block raises D3 and the outer block stays marked, so it raises D3 too."""
    cause = ValueError("inner failed")
    seen: list[BaseException | None] = []

    async def middle() -> None:
        async with async_atomic(savepoint=False):
            await mark_transaction(cause)

    async def outer() -> None:
        async with async_atomic():
            seen.append(await raised_by(middle()))

    outer_error = await raised_by(outer())
    return NestedMarked(seen[0], cause, None, outer_error, logged(env))


async def broken_block_exit(env: ExecEnv) -> tuple[BaseException | None, list[str]]:
    """A statement cancelled in the block breaks the transaction; the block catches the
    cancellation and exits normally."""

    async def body() -> None:
        async with async_atomic():
            env.default.queue(asyncio.CancelledError())
            await raised_by(current_executor(ALIAS).fetch_all(SELECT, None))

    error = await raised_by(body())
    return error, kinds(env)


# -- errors on the exit path (Decision 9) ----------------------------------------------------
@dataclass(frozen=True)
class ExitFailure:
    error: BaseException | None
    block_error: BaseException
    exit_error: BaseException
    in_flight: int
    after: BaseException | None = None
    outer_error: BaseException | None = None
    kinds: list[str] | None = None


async def outermost_exit_failing_after_a_block_error(env: ExecEnv) -> ExitFailure:
    """The block raises; its ROLLBACK fails with an exception Django's clauses do not swallow."""
    block_error = ValueError("block failed")
    exit_error = RuntimeError("rollback failed")

    async def body() -> None:
        async with async_atomic():
            fail_next_control(env, exit_error)
            raise block_error

    error = await raised_by(body())
    return ExitFailure(error, block_error, exit_error, registry.in_flight(ALIAS))


async def nested_exit_failing_after_a_block_error(env: ExecEnv) -> ExitFailure:
    """A nested block raises; its ROLLBACK TO SAVEPOINT fails with a non-``Error`` exception: the
    block's exception propagates with a note and the transaction is marked with the exit error."""
    block_error = ValueError("block failed")
    exit_error = RuntimeError("rollback to failed")
    seen: list[BaseException | None] = []

    async def inner() -> None:
        async with async_atomic():
            fail_next_control(env, exit_error)
            raise block_error

    async def outer() -> None:
        async with async_atomic():
            seen.append(await raised_by(inner()))
            seen.append(await raised_by(current_executor(ALIAS).fetch_all(SELECT, None)))

    outer_error = await raised_by(outer())
    return ExitFailure(
        seen[0],
        block_error,
        exit_error,
        registry.in_flight(ALIAS),
        after=seen[1],
        outer_error=outer_error,
        kinds=kinds(env),
    )


@dataclass(frozen=True)
class Interrupted:
    error: BaseException | None
    interrupt: BaseException
    marked: tuple[bool, Any]
    outer_error: BaseException | None


async def nested_release_interrupted(env: ExecEnv) -> Interrupted:
    """A nested block exits normally; its RELEASE SAVEPOINT is interrupted by a ``BaseException``
    (not a cancellation, so the executor is not broken): the transaction is marked with it."""
    interrupt = Interrupt("interrupted")
    seen: list[Any] = []

    async def inner() -> None:
        async with async_atomic():
            fail_next_control(env, interrupt)

    async def outer() -> None:
        async with async_atomic():
            executor: Any = current_executor(ALIAS)
            state = executor.transaction
            seen.append(await raised_by(inner()))
            seen.append((state.needs_rollback, state.rollback_exc))

    outer_error = await raised_by(outer())
    return Interrupted(seen[0], interrupt, seen[1], outer_error)


# -- tasks -------------------------------------------------------------------------------------
def _child_work(what: str) -> Any:
    from tests.support.transaction.unit_hooks import noop

    return {
        "query": lambda: call_current(ALIAS, "fetch_all"),
        "nested_block": lambda: enter_and_exit(async_atomic()),
        "on_commit": lambda: on_commit(noop),
    }[what]()


async def child_use_inside_a_block(env: ExecEnv, what: str) -> BaseException | None:
    """A ``gather`` child of the owner task queries, nests a block or calls ``on_commit``."""
    async with async_atomic():
        return await raised_by(in_gather_child(_child_work(what)))


async def child_on_commit_after_the_block(env: ExecEnv) -> BaseException | None:
    """A child task started inside a block calls ``on_commit`` after the block exited."""
    from tests.support.transaction.unit_hooks import noop

    exited = asyncio.Event()

    async def child() -> BaseException | None:
        await exited.wait()
        return await raised_by(on_commit(noop))

    async with async_atomic():
        task = asyncio.create_task(child())
    exited.set()
    return await task


class _Marker:
    """A local of the block's frame, watched through a weak reference."""


def _fail_the_next_control_call(
    env: ExecEnv, error: BaseException | None, entered: asyncio.Event
) -> None:
    """The next transaction-control call sets `entered` and raises `error`, or waits until
    cancelled (`None`)."""
    pending = [error]  # popped when raised: no cell of this closure keeps the error

    async def during() -> None:
        env.default.control_during = None
        entered.set()
        if pending[0] is None:
            await asyncio.Event().wait()
        raise cast(BaseException, pending.pop())

    env.default.control_during = during


async def _release_once_the_exit_gave_up(executor: PinnedExecutor, hold: Any) -> None:
    """Release the held close once the exit gave up waiting for it (giving up breaks the
    transaction): the pin exit then waits for that close."""

    async def gave_up() -> bool:
        return executor.broken

    await wait_until(gave_up, within=5.0, interval=0.01)
    hold.release()


async def _exit_with_a_held_stream_close(
    env: ExecEnv, monkeypatch: Any, seen: dict[str, Any]
) -> None:
    """A block whose task is being cancelled at its exit, with its stream's close held in another
    task: its COMMIT gives up waiting past the lowered bound, and only then is the close
    released."""
    from tests.support.aio import swallow_a_cancellation
    from tests.support.executors.rollback_streams import drops_streams, shorten_the_wait

    shorten_the_wait(monkeypatch)
    drops_streams(env.default)
    env.default.queue([(1,), (2,)])
    hold = seen["hold"] = env.default.hold_stream_closes()
    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    async with async_atomic():
        executor = current_executor(ALIAS)
        assert isinstance(executor, PinnedExecutor)
        stream = executor.stream(SELECT, None, 1)
        await stream.__aenter__()
        await anext(stream)
        seen["closer"] = asyncio.create_task(stream.close())
        await hold.wait_entered()
        seen["releaser"] = asyncio.create_task(_release_once_the_exit_gave_up(executor, hold))
        await swallow_a_cancellation()  # the exit runs while the task is cancelling


async def _exit_marked(env: ExecEnv, how: str, seen: dict[str, Any]) -> None:
    from tests.support.executors.fakes import LostConnection

    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    async with async_atomic():
        executor = current_executor(ALIAS)
        assert isinstance(executor, PinnedExecutor)
        if how == "broken":
            executor.broken = True
            executor.broken_by = LostConnection("gone")
        else:
            cast(Any, executor.transaction).mark_for_rollback(  # the core's state, read-only typed
                None if how == "marked-no-cause" else ValueError("earlier")
            )


async def _exit_out_of_order(env: ExecEnv, how: str, seen: dict[str, Any]) -> None:
    from django.db import OperationalError

    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    outer, inner = async_atomic(), async_atomic()
    await outer.__aenter__()
    await inner.__aenter__()
    if how == "misordered-rollback-failed":
        _fail_the_next_control_call(env, OperationalError("rollback failed"), seen["entered"])
    try:
        await outer.__aexit__(None, None, None)  # raises: a block it encloses is still open
    finally:
        await raised_by(inner.__aexit__(None, None, None))


async def _exit_with_a_failing_control_call(env: ExecEnv, how: str, seen: dict[str, Any]) -> None:
    from django.db import IntegrityError, InterfaceError, OperationalError

    from tests.support.executors.fakes import LostConnection

    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    failure = {
        "commit-failed": lambda: IntegrityError("a deferred constraint failed at COMMIT"),
        "commit-lost": lambda: LostConnection("gone"),
        "commit-observer-error": lambda: ValueError("an observer's error at COMMIT"),
        "rollback-failed": lambda: OperationalError("rollback failed"),
        "release-failed": lambda: InterfaceError("release failed"),
        "savepoint-rollback-failed": lambda: OperationalError("rollback to savepoint failed"),
        "nested-cancelled": lambda: None,  # the RELEASE waits until the task is cancelled
    }[how]()
    env.default.disconnect_errors = (LostConnection,)
    if how in ("commit-failed", "commit-lost", "commit-observer-error", "rollback-failed"):
        async with async_atomic():
            _fail_the_next_control_call(env, failure, seen["entered"])
            del failure  # no local of this frame may keep the error
            if how == "rollback-failed":
                raise ValueError("the body failed")
        return
    async with async_atomic(), async_atomic():  # a nested block: it RELEASEs or rolls back to
        _fail_the_next_control_call(env, failure, seen["entered"])  # its savepoint
        del failure
        if how == "savepoint-rollback-failed":
            raise ValueError("the body failed")


async def _exit_refused_in_another_task(seen: dict[str, Any]) -> None:
    """A block's exit run by another task is refused (it raises); the owner's own exit then
    finds no open block (`RuntimeError`, dropped)."""
    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    block = async_atomic()
    await block.__aenter__()
    try:
        await asyncio.create_task(block.__aexit__(None, None, None))
    finally:
        await raised_by(block.__aexit__(None, None, None))


async def _exit_kept_inside_a_raw_pin(env: ExecEnv, seen: dict[str, Any]) -> None:
    """Inside a raw `pin()`, a block's COMMIT fails with an error that is not the database's: the
    state stays marked in the executor's slot until that pin's exit."""
    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    async with pin(ALIAS), async_atomic():
        failure = ValueError("an observer's error at COMMIT")
        _fail_the_next_control_call(env, failure, seen["entered"])
        del failure  # no local of this frame may keep the error


async def _exit_with_a_failing_stream_close(env: ExecEnv, how: str, seen: dict[str, Any]) -> None:
    """A block whose exit closes an open stream before its COMMIT, RELEASE SAVEPOINT, ROLLBACK or
    ROLLBACK TO SAVEPOINT (a nested block for the `release-` and `savepoint-rollback-` shapes, a
    body error for the `rollback-` and `savepoint-rollback-` ones), and that close fails, loses
    the connection or waits (held) until the task is cancelled."""
    from tests.support.executors.fakes import LostConnection

    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    env.default.disconnect_errors = (LostConnection,)
    async with async_atomic():
        if how.startswith(("release-", "savepoint-rollback-")):
            async with async_atomic():
                await _open_a_stream_whose_close_fails(env, how, seen)
                if how.startswith("savepoint-rollback-"):
                    raise ValueError("the body failed")
        else:
            await _open_a_stream_whose_close_fails(env, how, seen)
            if how.startswith("rollback-"):
                raise ValueError("the body failed")


async def _open_a_stream_whose_close_fails(env: ExecEnv, how: str, seen: dict[str, Any]) -> None:
    from django.db import OperationalError

    from tests.support.executors.fakes import LostConnection

    executor = current_executor(ALIAS)
    assert isinstance(executor, PinnedExecutor)
    env.default.queue([(1,), (2,)])
    stream = executor.stream(SELECT, None, 1)
    await stream.__aenter__()
    await anext(stream)
    if how.endswith("-close-lost"):
        env.default.fail_next("stream_close", LostConnection("gone"))
    elif how.endswith("-own-close-cancelled"):
        seen["hold"] = env.default.hold_stream_closes()  # the exit's own close waits
    elif how.endswith("-wait-cancelled"):
        hold = seen["hold"] = env.default.hold_stream_closes()
        seen["closer"] = asyncio.create_task(stream.close())  # the exit waits for this close
        await hold.wait_entered()
    else:
        env.default.fail_next("stream_close", OperationalError("the close failed"))
    seen["entered"].set()


async def _exit_dropping_streams(env: ExecEnv, how: str, seen: dict[str, Any]) -> None:
    """On a driver whose ROLLBACK discards open streams, a body error's ROLLBACK (passed at once,
    a stream still open) fails (`"dropping-rollback-failed"`) or waits until the task is
    cancelled (`"dropping-rollback-interrupted"`)."""
    from django.db import OperationalError

    from tests.support.executors.rollback_streams import drops_streams

    drops_streams(env.default)
    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    async with async_atomic():
        await _open_a_stream(env)
        failure = None if how.endswith("-interrupted") else OperationalError("rollback failed")
        _fail_the_next_control_call(env, failure, seen["entered"])
        del failure  # no local of this frame may keep the error
        raise ValueError("the body failed")


async def _open_a_stream(env: ExecEnv) -> None:
    executor = current_executor(ALIAS)
    assert isinstance(executor, PinnedExecutor)
    env.default.queue([(1,), (2,)])
    stream = executor.stream(SELECT, None, 1)
    await stream.__aenter__()
    await anext(stream)


class ScenarioEnded(Exception):
    """Raised by a scenario whose own exits raise nothing (or nothing that reaches it) once they
    are done."""


async def _exit_after_the_raw_pin(how: str, seen: dict[str, Any]) -> None:
    """A block entered inside a raw `pin()` is left after that pin exited: by its own exit
    (`"exit-after-the-raw-pin"`), after a nested block (with a savepoint) left there first
    (`"nested-exit-after-the-raw-pin"`: the nested exit's error is dropped), or by closing the
    async generator stopped inside it (`"generator-closed-after-the-raw-pin"`)."""
    if how == "generator-closed-after-the-raw-pin":
        generator = _stopped_inside_a_block(seen)
        async with pin(ALIAS):
            await anext(generator)
        await generator.aclose()  # the exit's error is a note on GeneratorExit: aclose() returns
        raise ScenarioEnded("the generator was closed")
    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    block, nested = async_atomic(), async_atomic()
    async with pin(ALIAS):
        await block.__aenter__()
        if how == "nested-exit-after-the-raw-pin":
            await nested.__aenter__()
    if how == "nested-exit-after-the-raw-pin":
        await raised_by(nested.__aexit__(None, None, None))  # it marks the state
    await block.__aexit__(None, None, None)


async def _nested_exit_after_the_outer_and_the_raw_pin(how: str, seen: dict[str, Any]) -> None:
    """Blocks entered inside a raw `pin()`; the pin exits, the outermost block is left (its error
    dropped), then a nested block: one with a savepoint
    (`"nested-exit-after-the-outer-and-the-raw-pin"`), or the middle one of three, out of nesting
    order (`"misordered-exit-after-the-outer-and-the-raw-pin"`, the innermost one left last)."""
    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    outer, nested, inner = async_atomic(), async_atomic(), async_atomic()
    async with pin(ALIAS):
        await outer.__aenter__()
        await nested.__aenter__()
        if how.startswith("misordered-"):
            await inner.__aenter__()
    await raised_by(outer.__aexit__(None, None, None))
    try:
        await nested.__aexit__(None, None, None)
    finally:
        if how.startswith("misordered-"):
            await raised_by(inner.__aexit__(None, None, None))


async def _stopped_inside_a_block(seen: dict[str, Any]) -> AsyncGenerator[None]:
    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    async with async_atomic():
        yield


async def _observed(run: Coroutine[Any, Any, None], events: list[str]) -> None:
    """`run` with an observer subscribed (calls then go through `hooks.Outcome`) that notes the
    name and kind of each event in `events` (never the event: its error would be kept)."""
    from asyncopation import observe

    def note(event: Any) -> None:
        events.append(f"{event.name} {event.kind}")

    with observe(note):
        await run


def _fail_the_first_statement(env: ExecEnv) -> None:
    """The next statement fails with a database error inside the driver call, once."""
    from django.db import ProgrammingError

    calls: list[int] = []

    async def during() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise ProgrammingError("the statement failed")

    env.default.during = during


async def _swallow_a_failed_statement(
    execute: Any, sql: str, params: Any, many: bool, context: Any
) -> Any:
    from django.db import ProgrammingError

    try:
        return await execute(sql, params, many, context)
    except ProgrammingError:
        return []


async def _retry_a_failed_statement(
    execute: Any, sql: str, params: Any, many: bool, context: Any
) -> Any:
    from django.db import ProgrammingError

    try:
        return await execute(sql, params, many, context)
    except ProgrammingError:
        pass
    return await execute(sql, params, many, context)


async def _statement_recovered_by_an_interceptor(
    env: ExecEnv, how: str, seen: dict[str, Any]
) -> None:
    """In a block, an interceptor swallows (`"interceptor-swallows-a-failed-statement"`) or
    retries (`"interceptor-retries-a-failed-statement"`) a statement whose driver call failed;
    the block commits, and the scenario then raises `ScenarioEnded`."""
    from asyncopation import intercept

    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    interceptor = (
        _swallow_a_failed_statement
        if how.endswith("-swallows-a-failed-statement")
        else _retry_a_failed_statement
    )
    with intercept(interceptor):
        async with async_atomic():
            _fail_the_first_statement(env)
            await current_executor(ALIAS).fetch_all(SELECT, None)
    raise ScenarioEnded("the block committed")


async def _chunk_read_failed(env: ExecEnv, how: str, seen: dict[str, Any]) -> None:
    """In a block, a stream's chunk read fails with a database error: the error leaves the block
    (`"chunk-read-failed"`, the block rolls back), or the body catches it
    (`"chunk-read-failed-caught"`: the block commits, and the scenario then raises
    `ScenarioEnded`)."""
    from django.db import ProgrammingError

    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    async with async_atomic():
        env.default.queue([(1,), (2,), (3,)])
        async with current_executor(ALIAS).stream(SELECT, None, 1) as chunks:
            await anext(chunks)
            env.default.fail_next("chunk", ProgrammingError("the chunk read failed"))
            if how == "chunk-read-failed":
                await anext(chunks)
            await raised_by(anext(chunks))
    raise ScenarioEnded("the block committed")


def _exit_scenario(
    env: ExecEnv, monkeypatch: Any, how: str, seen: dict[str, Any]
) -> Coroutine[Any, Any, None]:
    from tests.support.executors.rollback_streams import drops_streams

    if how.startswith("observed-"):
        run = _exit_scenario(env, monkeypatch, how.removeprefix("observed-"), seen)
        return _observed(run, seen["events"])
    if how.startswith("interceptor-"):
        return _statement_recovered_by_an_interceptor(env, how, seen)
    if how.startswith("chunk-read-failed"):
        return _chunk_read_failed(env, how, seen)
    if how.startswith("dropping-") and how.endswith("-wait-cancelled"):
        drops_streams(env.default)
        return _exit_with_a_failing_stream_close(env, how.removeprefix("dropping-"), seen)
    if how.endswith("-exit-after-the-outer-and-the-raw-pin"):
        return _nested_exit_after_the_outer_and_the_raw_pin(how, seen)
    if how == "gave-up":
        return _exit_with_a_held_stream_close(env, monkeypatch, seen)
    if how.startswith("misordered"):
        return _exit_out_of_order(env, how, seen)
    if how == "foreign-refused":
        return _exit_refused_in_another_task(seen)
    if how == "kept-inside-a-raw-pin":
        return _exit_kept_inside_a_raw_pin(env, seen)
    if how in _AFTER_THE_RAW_PIN:
        return _exit_after_the_raw_pin(how, seen)
    if how.startswith("dropping-"):
        return _exit_dropping_streams(env, how, seen)
    if how in _STREAM_CLOSES:
        return _exit_with_a_failing_stream_close(env, how, seen)
    if how in ("broken", "marked", "marked-no-cause"):
        return _exit_marked(env, how, seen)
    return _exit_with_a_failing_control_call(env, how, seen)


async def _cancel_until_done(task: asyncio.Task[None]) -> BaseException | None:
    """Cancel `task` each time it is still waiting after a few loop steps (a wait it ends may be
    followed by another one, as the pin exit's wait for a close under way)."""
    from tests.support.aio import yield_to_the_loop

    for _ in range(5):
        await yield_to_the_loop(10)
        if task.done():
            break
        task.cancel()
    return await raised_by(task)


_CANCELLED = frozenset(
    {
        "nested-cancelled",
        "commit-own-close-cancelled",
        "commit-wait-cancelled",
        "rollback-own-close-cancelled",
        "rollback-wait-cancelled",
        "release-wait-cancelled",
        "savepoint-rollback-wait-cancelled",
        "dropping-rollback-interrupted",
        "dropping-commit-wait-cancelled",
        "dropping-rollback-wait-cancelled",
        "dropping-release-wait-cancelled",
        "dropping-savepoint-rollback-wait-cancelled",
    }
)
_STREAM_CLOSES = frozenset(
    {
        "commit-close-failed",
        "commit-close-lost",
        "rollback-close-failed",
        "release-close-failed",
        "commit-own-close-cancelled",
        "commit-wait-cancelled",
        "rollback-own-close-cancelled",
        "rollback-wait-cancelled",
        "release-wait-cancelled",
        "savepoint-rollback-wait-cancelled",
    }
)
_AFTER_THE_RAW_PIN = frozenset(
    {
        "exit-after-the-raw-pin",
        "nested-exit-after-the-raw-pin",
        "generator-closed-after-the-raw-pin",
        "nested-exit-after-the-outer-and-the-raw-pin",
        "misordered-exit-after-the-outer-and-the-raw-pin",
    }
)
_NO_FAILING_CONTROL_CALL = frozenset(
    {"broken", "marked", "marked-no-cause", "gave-up", "misordered", "foreign-refused"}
    | {"chunk-read-failed", "chunk-read-failed-caught"}
    | {"interceptor-swallows-a-failed-statement", "interceptor-retries-a-failed-statement"}
    | _AFTER_THE_RAW_PIN
)


def _exit_errors() -> dict[str, type[BaseException]]:
    from django.db import IntegrityError, InterfaceError, OperationalError, ProgrammingError
    from django.db.transaction import TransactionManagementError

    from asyncopation import ConcurrentQueryError
    from tests.support.executors.fakes import LostConnection

    # how the exit goes -> the error it raises (a body error wins where the body failed)
    return {
        "broken": TransactionManagementError,
        "marked": TransactionManagementError,
        "marked-no-cause": TransactionManagementError,
        "gave-up": TransactionManagementError,
        "misordered": RuntimeError,
        "misordered-rollback-failed": RuntimeError,
        "commit-failed": IntegrityError,
        "commit-lost": LostConnection,
        "commit-observer-error": ValueError,
        "rollback-failed": ValueError,
        "release-failed": InterfaceError,
        "savepoint-rollback-failed": ValueError,
        "nested-cancelled": asyncio.CancelledError,
        "foreign-refused": ConcurrentQueryError,
        "kept-inside-a-raw-pin": ValueError,
        "commit-close-failed": OperationalError,
        "commit-close-lost": LostConnection,
        "rollback-close-failed": ValueError,
        "release-close-failed": OperationalError,
        "commit-own-close-cancelled": asyncio.CancelledError,
        "commit-wait-cancelled": asyncio.CancelledError,
        "rollback-own-close-cancelled": asyncio.CancelledError,
        "rollback-wait-cancelled": asyncio.CancelledError,
        "release-wait-cancelled": asyncio.CancelledError,
        "savepoint-rollback-wait-cancelled": asyncio.CancelledError,
        "dropping-rollback-failed": ValueError,
        "dropping-rollback-interrupted": asyncio.CancelledError,
        "observed-commit-lost": LostConnection,
        "observed-rollback-failed": ValueError,
        "observed-release-failed": InterfaceError,
        "observed-commit-close-failed": OperationalError,
        "exit-after-the-raw-pin": ConcurrentQueryError,
        "nested-exit-after-the-raw-pin": ConcurrentQueryError,
        "generator-closed-after-the-raw-pin": ScenarioEnded,
        "nested-exit-after-the-outer-and-the-raw-pin": ConcurrentQueryError,
        "misordered-exit-after-the-outer-and-the-raw-pin": RuntimeError,
        "dropping-commit-wait-cancelled": asyncio.CancelledError,
        "dropping-rollback-wait-cancelled": asyncio.CancelledError,
        "dropping-release-wait-cancelled": asyncio.CancelledError,
        "dropping-savepoint-rollback-wait-cancelled": asyncio.CancelledError,
        "interceptor-swallows-a-failed-statement": ScenarioEnded,
        "interceptor-retries-a-failed-statement": ScenarioEnded,
        "observed-chunk-read-failed": ProgrammingError,
        "observed-chunk-read-failed-caught": ScenarioEnded,
    }


EXIT_ERRORS = _exit_errors()
EXIT_SHAPES = [pytest.param(how, error, id=how) for how, error in EXIT_ERRORS.items()]
EXIT_HOWS = list(EXIT_ERRORS)


@dataclass(frozen=True)
class ExitPath:
    calls: tuple[str, ...]
    events: tuple[str, ...]
    drops: bool


_TX = ("query_started transaction", "query_finished transaction")
_QUERY = ("query_started query", "query_finished query")


def _exit_paths() -> dict[str, ExitPath]:
    # how the exit goes -> what its scenario reached: the driver calls recorded (a call failed
    # before the driver is not), the observer events of an `observed-` shape, and whether the
    # driver's ROLLBACK discards open streams (a twin shape whose helper lost its stream, its
    # observer or its driver would show the twin's path instead)
    return {
        "broken": ExitPath(("begin", "rollback"), (), drops=False),
        "marked": ExitPath(("begin", "rollback"), (), drops=False),
        "marked-no-cause": ExitPath(("begin", "rollback"), (), drops=False),
        "gave-up": ExitPath(("begin", "stream", "rollback"), (), drops=True),
        "misordered": ExitPath(("begin", "savepoint", "rollback"), (), drops=False),
        "misordered-rollback-failed": ExitPath(("begin", "savepoint", "rollback"), (), drops=False),
        "commit-failed": ExitPath(("begin", "rollback"), (), drops=False),
        "commit-lost": ExitPath(("begin", "rollback"), (), drops=False),
        "commit-observer-error": ExitPath(("begin", "rollback"), (), drops=False),
        "rollback-failed": ExitPath(("begin", "rollback"), (), drops=False),
        "release-failed": ExitPath(("begin", "savepoint", "rollback"), (), drops=False),
        "savepoint-rollback-failed": ExitPath(("begin", "savepoint", "rollback"), (), drops=False),
        "nested-cancelled": ExitPath(("begin", "savepoint", "rollback"), (), drops=False),
        "foreign-refused": ExitPath(("begin", "rollback"), (), drops=False),
        "kept-inside-a-raw-pin": ExitPath(("begin", "rollback"), (), drops=False),
        "commit-close-failed": ExitPath(("begin", "stream", "rollback"), (), drops=False),
        "commit-close-lost": ExitPath(("begin", "stream", "rollback"), (), drops=False),
        "rollback-close-failed": ExitPath(("begin", "stream", "rollback"), (), drops=False),
        "release-close-failed": ExitPath(
            (
                "begin",
                "savepoint",
                "stream",
                "rollback_to_savepoint",
                "release_savepoint",
                "rollback",
            ),
            (),
            drops=False,
        ),
        "commit-own-close-cancelled": ExitPath(("begin", "stream", "rollback"), (), drops=False),
        "commit-wait-cancelled": ExitPath(("begin", "stream", "rollback"), (), drops=False),
        "rollback-own-close-cancelled": ExitPath(("begin", "stream", "rollback"), (), drops=False),
        "rollback-wait-cancelled": ExitPath(("begin", "stream", "rollback"), (), drops=False),
        "release-wait-cancelled": ExitPath(
            ("begin", "savepoint", "stream", "rollback"), (), drops=False
        ),
        "savepoint-rollback-wait-cancelled": ExitPath(
            ("begin", "savepoint", "stream", "rollback"), (), drops=False
        ),
        "dropping-rollback-failed": ExitPath(("begin", "stream", "rollback"), (), drops=True),
        "dropping-rollback-interrupted": ExitPath(("begin", "stream", "rollback"), (), drops=True),
        "observed-commit-lost": ExitPath(("begin", "rollback"), _TX + _TX, drops=False),
        "observed-rollback-failed": ExitPath(("begin", "rollback"), _TX + _TX, drops=False),
        "observed-release-failed": ExitPath(
            ("begin", "savepoint", "rollback"), _TX + _QUERY + _QUERY + _TX, drops=False
        ),
        "observed-commit-close-failed": ExitPath(
            ("begin", "stream", "rollback"), _TX + _QUERY + _TX, drops=False
        ),
        "exit-after-the-raw-pin": ExitPath(("begin", "rollback"), (), drops=False),
        "nested-exit-after-the-raw-pin": ExitPath(
            ("begin", "savepoint", "rollback"), (), drops=False
        ),
        "generator-closed-after-the-raw-pin": ExitPath(("begin", "rollback"), (), drops=False),
        "nested-exit-after-the-outer-and-the-raw-pin": ExitPath(
            ("begin", "savepoint", "rollback"), (), drops=False
        ),
        "misordered-exit-after-the-outer-and-the-raw-pin": ExitPath(
            ("begin", "savepoint", "savepoint", "rollback"), (), drops=False
        ),
        "dropping-commit-wait-cancelled": ExitPath(("begin", "stream", "rollback"), (), drops=True),
        "dropping-rollback-wait-cancelled": ExitPath(
            ("begin", "stream", "rollback"), (), drops=True
        ),
        "dropping-release-wait-cancelled": ExitPath(
            ("begin", "savepoint", "stream", "rollback"), (), drops=True
        ),
        "dropping-savepoint-rollback-wait-cancelled": ExitPath(
            ("begin", "savepoint", "stream", "rollback"), (), drops=True
        ),
        "interceptor-swallows-a-failed-statement": ExitPath(("begin", "commit"), (), drops=False),
        "interceptor-retries-a-failed-statement": ExitPath(
            ("begin", "fetch_all", "commit"), (), drops=False
        ),
        "observed-chunk-read-failed": ExitPath(
            ("begin", "stream", "rollback"), _TX + _QUERY + _TX, drops=False
        ),
        "observed-chunk-read-failed-caught": ExitPath(
            ("begin", "stream", "commit"), _TX + _QUERY + _TX, drops=False
        ),
    }


EXIT_PATHS = _exit_paths()
EXIT_PATH_SHAPES = [pytest.param(how, path, id=how) for how, path in EXIT_PATHS.items()]


@dataclass(frozen=True)
class ExitFrame:
    alive: bool  # a local of the block's frame outlived the dropped error
    error_type: type[BaseException]
    error_text: str
    calls: tuple[str, ...]  # the driver calls the scenario reached (a failed one is not recorded)
    events: tuple[str, ...]  # the observer events of an `observed-` shape: "<name> <kind>"
    drops: bool  # the driver's ROLLBACK discards open streams

    @property
    def path(self) -> ExitPath:
        return ExitPath(self.calls, self.events, self.drops)


async def exit_error_leaves_the_block_frame_alive(
    env: ExecEnv, monkeypatch: Any, *, how: str
) -> ExitFrame:
    """With the cyclic GC off, does a local of the block's frame outlive the error its exit raised
    once that error is dropped (a reference cycle through the error's traceback would keep it)?
    The block exits normally while `how` is `"broken"` (a lost connection broke it), `"marked"`
    (marked with a cause), `"marked-no-cause"`, or `"gave-up"` (its task is being cancelled and
    its COMMIT gave up waiting for another task's close of its stream, past the lowered bound);
    `"misordered"` leaves the outermost block while a block it encloses is open, and
    `"misordered-rollback-failed"` also fails its ROLLBACK; `"commit-failed"` fails the COMMIT
    with a database error (the exit then rolls back); `"commit-lost"` loses the connection
    at COMMIT, `"commit-observer-error"` fails it with an error that is not the database's (the
    state stays marked until the pin exits); `"rollback-failed"` fails the ROLLBACK after a body
    error; `"release-failed"` fails a nested block's RELEASE SAVEPOINT,
    `"savepoint-rollback-failed"` its ROLLBACK TO SAVEPOINT after a body error, and
    `"nested-cancelled"` cancels the task while that RELEASE waits; `"foreign-refused"` refuses a
    block's exit run by another task; `"kept-inside-a-raw-pin"` fails a COMMIT inside a raw `pin()`
    with an error that is not the database's, so the state stays marked until that pin's exit.
    The exit closes an open stream first and that close fails (`"commit-close-failed"`,
    `"rollback-close-failed"` after a body error, `"release-close-failed"` in a nested block),
    loses the connection (`"commit-close-lost"`), or waits until the task is cancelled: the
    exit's own close (`"commit-own-close-cancelled"`, `"rollback-own-close-cancelled"`) or its
    wait for another task's close (`"commit-wait-cancelled"`, `"rollback-wait-cancelled"`, and in
    a nested block `"release-wait-cancelled"`, `"savepoint-rollback-wait-cancelled"`). On a
    driver whose ROLLBACK discards open streams, a body error's ROLLBACK fails
    (`"dropping-rollback-failed"`) or waits until the task is cancelled
    (`"dropping-rollback-interrupted"`), and the `dropping-*-wait-cancelled` shapes run the
    wait shapes above on it (its outermost ROLLBACK does not wait: the pin exit's wait is the one
    cancelled). An `observed-` shape runs the shape it names with an observer subscribed;
    `"observed-chunk-read-failed"` fails a stream's chunk read in the block, and
    `"observed-chunk-read-failed-caught"` catches that error in the body. An interceptor swallows
    (`"interceptor-swallows-a-failed-statement"`) or retries
    (`"interceptor-retries-a-failed-statement"`) a statement whose driver call failed.
    `"exit-after-the-raw-pin"` leaves a block entered inside a raw `pin()` after that pin exited,
    `"nested-exit-after-the-raw-pin"` leaves a nested block with a savepoint there first,
    `"nested-exit-after-the-outer-and-the-raw-pin"` and
    `"misordered-exit-after-the-outer-and-the-raw-pin"` leave a nested block after the outermost
    one (the second out of nesting order), and `"generator-closed-after-the-raw-pin"` closes there
    an async generator stopped inside a block. A scenario whose own exits raise nothing that
    reaches it raises `ScenarioEnded` once they are done. Each shape is one of the exits ADR-0011
    Validation names."""
    seen: dict[str, Any] = {"entered": asyncio.Event(), "events": []}
    run = _exit_scenario(env, monkeypatch, how, seen)
    base = how.removeprefix("observed-")
    gc.collect()
    gc.disable()
    task: asyncio.Task[None] | None = None
    try:
        if base in _CANCELLED:
            task = asyncio.create_task(run)
            await asyncio.wait_for(seen["entered"].wait(), 5.0)
            error = await _cancel_until_done(task)
        else:
            error = await raised_by(run)
        assert error is not None
        # the scenario reached the control call it fails (all but the shapes without one:
        # `_NO_FAILING_CONTROL_CALL`)
        assert seen["entered"].is_set() or base in _NO_FAILING_CONTROL_CALL
        error_type, error_text = type(error), str(error)
        del error
        await asyncio.sleep(0)
        return ExitFrame(
            seen["ref"]() is not None,
            error_type,
            error_text,
            tuple(env.default.kinds()),
            tuple(seen["events"]),
            env.default.capabilities.rollback_discards_open_streams,
        )
    finally:
        env.default.control_during = None
        if task is not None and not task.done():
            task.cancel()  # the wait for its control call timed out
            await raised_by(task)
        del task
        current = asyncio.current_task()
        assert current is not None
        while current.cancelling():
            current.uncancel()  # what `swallow_a_cancellation` left on the test's own task
        hold = seen.pop("hold", None)
        if hold is not None:
            hold.release()
        for name in ("releaser", "closer"):
            pending = seen.pop(name, None)
            if pending is not None:
                await raised_by(pending)
        gc.enable()
        gc.collect()


@dataclass(frozen=True)
class RefusedExitInsideAPin:
    exit_error: BaseException | None  # what the other task's exit raised
    statement_error: BaseException | None  # the owner's next statement, the pin still open


async def statement_after_a_refused_exit_inside_a_pin(env: ExecEnv) -> RefusedExitInsideAPin:
    """Inside a raw `pin()`, another task leaves a block the owner entered once: its COMMIT
    request is refused (the owner check), the pin stays open, and the owner runs a statement."""
    async with pin(ALIAS) as executor:
        block = async_atomic()
        await block.__aenter__()
        exit_error = await raised_by(asyncio.create_task(block.__aexit__(None, None, None)))
        statement_error = await raised_by(executor.fetch_all(SELECT, None))
    return RefusedExitInsideAPin(exit_error, statement_error)


@dataclass(frozen=True)
class KeptStateAfterThePin:
    kept_before: bool  # the refused exit left the block's state in the slot
    slot_after: Any  # the executor's `transaction` slot once the pin exited
    rollback_exc_after: BaseException | None  # the kept state's error once the pin exited
    needs_rollback_after: bool  # the kept state's mark once the pin exited
    pin_error: BaseException | None  # what leaving the pin raised


async def kept_state_after_a_raw_pin_exit(
    env: ExecEnv, *, pin_exit_fails: bool
) -> KeptStateAfterThePin:
    """Inside a raw `pin()`, another task's exit of a block the owner entered is refused, so the
    block's state stays marked in the executor's slot; then the pin exits, normally or with a
    stream close that fails (`pin_exit_fails`: a stream the block opened is still open)."""
    from django.db import OperationalError

    seen: dict[str, Any] = {}

    async def inside_a_pin() -> None:
        async with pin(ALIAS) as executor:
            seen["executor"] = executor
            block = async_atomic()
            await block.__aenter__()
            state = seen["state"] = executor.transaction
            if pin_exit_fails:
                env.default.queue([(1,), (2,)])
                stream = executor.stream(SELECT, None, 1)
                await stream.__aenter__()
                await anext(stream)
                env.default.fail_next("stream_close", OperationalError("the close failed"))
            await raised_by(asyncio.create_task(block.__aexit__(None, None, None)))
            seen["kept"] = state is not None and executor.transaction is state
            seen["kept"] = seen["kept"] and cast(Any, state).rollback_exc is not None

    pin_error = await raised_by(inside_a_pin())
    return KeptStateAfterThePin(
        seen["kept"],
        seen["executor"].transaction,
        seen["state"].rollback_exc,
        seen["state"].needs_rollback,
        pin_error,
    )


@dataclass(frozen=True)
class LeftAfterThePin:
    outer_error: BaseException | None  # what leaving the outer block raised
    nested_error: BaseException | None  # what leaving the nested block raised then


async def nested_block_left_after_the_outer_one_and_the_raw_pin(
    *, savepoint: bool
) -> LeftAfterThePin:
    """Inside a raw `pin()`, a block and a nested one (`savepoint`) are entered; the pin exits,
    then the outer block is left, then the nested one."""
    outer, nested = async_atomic(), async_atomic(savepoint=savepoint)
    async with pin(ALIAS):
        await outer.__aenter__()
        await nested.__aenter__()
    outer_error = await raised_by(outer.__aexit__(None, None, None))
    nested_error = await raised_by(nested.__aexit__(None, None, None))
    return LeftAfterThePin(outer_error, nested_error)

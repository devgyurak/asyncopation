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


def _named(error: BaseException | None) -> str | None:
    return None if error is None else type(error).__name__


def _contexts(error: BaseException) -> tuple[str, ...]:
    """The types along the `__context__` chain of `error` (at most five)."""
    names: list[str] = []
    context = error.__context__
    while context is not None and len(names) < 5:
        names.append(type(context).__name__)
        context = context.__context__
    return tuple(names)


def _note(seen: dict[str, Any], what: str, error: BaseException | None) -> None:
    """Note in the shape's path what one of its scenario's other exits raised: its type only (the
    error itself would be kept)."""
    seen["notes"].append(f"{what}: {_named(error)}")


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
        _note(seen, "inner", await raised_by(inner.__aexit__(None, None, None)))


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
        _note(seen, "the owner's exit", await raised_by(block.__aexit__(None, None, None)))


async def _exit_kept_inside_a_raw_pin(env: ExecEnv, seen: dict[str, Any]) -> None:
    """Inside a raw `pin()`, a block's COMMIT fails with an error that is not the database's: the
    state stays marked in the executor's slot until that pin's exit."""
    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    async with pin(ALIAS):
        try:
            async with async_atomic():
                executor = current_executor(ALIAS)
                assert isinstance(executor, PinnedExecutor)
                failure = ValueError("an observer's error at COMMIT")
                _fail_the_next_control_call(env, failure, seen["entered"])
                del failure  # no local of this frame may keep the error
        finally:
            seen["notes"].append(f"kept in the slot: {executor.transaction is not None}")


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
    (`"nested-exit-after-the-raw-pin"`: the nested exit's error is dropped), after a nested block
    left there with a body error (`"nested-exit-with-a-body-error-after-the-raw-pin"`, its
    ROLLBACK TO SAVEPOINT refused, and `"nested-no-savepoint-exit-with-a-body-error-after-the-raw-
    pin"`, the body error kept on the state until this exit), or by closing the async generator
    stopped inside it (`"generator-closed-after-the-raw-pin"`). The nested exit's error is noted
    in the path."""
    if how == "generator-closed-after-the-raw-pin":
        generator = _stopped_inside_a_block(seen)
        async with pin(ALIAS):
            await anext(generator)
        # the exit's error is a note on GeneratorExit: aclose() returns
        _note(seen, "aclose()", await raised_by(generator.aclose()))
        raise ScenarioEnded("the generator was closed")
    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    block = async_atomic()
    nested = async_atomic(savepoint=not how.startswith("nested-no-savepoint-"))
    async with pin(ALIAS):
        await block.__aenter__()
        if how != "exit-after-the-raw-pin":
            await nested.__aenter__()
    if how == "nested-exit-after-the-raw-pin":
        _note(seen, "nested", await raised_by(nested.__aexit__(None, None, None)))  # it marks
    elif how != "exit-after-the-raw-pin":  # the state, and with a savepoint so does a body error
        _note(seen, "nested", await raised_by(_leave_with_a_body_error(nested)))
    await block.__aexit__(None, None, None)


async def _leave_with_a_body_error(block: Any) -> None:
    """Leave `block` as `async with` does when its body raised."""
    try:
        raise ValueError("the body failed")
    except ValueError as error:
        if not await block.__aexit__(type(error), error, error.__traceback__):
            raise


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
    _note(seen, "outer", await raised_by(outer.__aexit__(None, None, None)))
    try:
        await nested.__aexit__(None, None, None)
    finally:
        if how.startswith("misordered-"):
            _note(seen, "inner", await raised_by(inner.__aexit__(None, None, None)))


async def _stopped_inside_a_block(seen: dict[str, Any]) -> AsyncGenerator[None]:
    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    async with async_atomic():
        yield


def _event_note(event: Any) -> str:
    failed = "" if event.error is None else f" {type(event.error).__name__}"
    return f"{event.name} {event.kind}{failed}"


async def _observed(run: Coroutine[Any, Any, None], events: list[str]) -> None:
    """`run` with an observer subscribed (calls then go through `hooks.Outcome`) that notes the
    name and kind of each event in `events`, and the type of its error (never the event: its error
    would be kept)."""
    from asyncopation import observe

    def note(event: Any) -> None:
        events.append(_event_note(event))

    with observe(note):
        await run


def _fail_the_first_statement(env: ExecEnv) -> list[int]:
    """The next statement fails with a database error inside the driver call, once; the returned
    list counts the statements' driver calls."""
    from django.db import ProgrammingError

    calls: list[int] = []

    async def during() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise ProgrammingError("the statement failed")

    env.default.during = during
    return calls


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
            calls = _fail_the_first_statement(env)
            await current_executor(ALIAS).fetch_all(SELECT, None)
    seen["notes"].append(f"driver calls of the statement: {len(calls)}")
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


class ObserverAbort(BaseException):
    """What an observer raises to stop a call (an `Exception` it raises is only logged)."""


async def _observer_aborts(env: ExecEnv, how: str, seen: dict[str, Any]) -> None:
    """An observer raises `ObserverAbort` on the finished event of a block's COMMIT
    (`"observer-aborts-at-commit"`), of a COMMIT that failed (`"observer-aborts-at-a-failed-
    commit"`), or on the started event of the ROLLBACK after a body error
    (`"observer-aborts-at-rollback"`)."""
    from django.db import IntegrityError

    from asyncopation import observe

    sql, name = (
        ("ROLLBACK", "query_started") if how.endswith("-rollback") else ("COMMIT", "query_finished")
    )

    def abort(event: Any) -> None:
        seen["events"].append(_event_note(event))
        if event.name == name and event.sql == sql:
            raise ObserverAbort(f"an observer stopped the {sql}")

    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    with observe(abort):
        async with async_atomic():
            if how.endswith("-failed-commit"):
                failure = IntegrityError("a deferred constraint failed at COMMIT")
                _fail_the_next_control_call(env, failure, seen["entered"])
                del failure  # no local of this frame may keep the error
            if how.endswith("-rollback"):
                raise ValueError("the body failed")


async def _stream_left_with_an_error(env: ExecEnv, how: str, seen: dict[str, Any]) -> None:
    """In a block, the body of `async with` on a stream raises and that stream's close fails
    (`"stream-body-error-close-failed"`; caught in the block by
    `"stream-body-error-close-failed-caught"`, which then raises `ScenarioEnded`) or loses the
    connection (`"stream-body-error-close-lost"`), or a chunk read fails and so does the close
    (`"chunk-read-and-stream-close-failed"`): the close error is a note on the body's."""
    from tests.support.executors.fakes import LostConnection

    env.default.disconnect_errors = (LostConnection,)
    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    async with async_atomic():
        env.default.queue([(1,), (2,), (3,)])
        stream = current_executor(ALIAS).stream(SELECT, None, 1)
        if how.endswith("-caught"):
            _note(seen, "the stream", await raised_by(_read_then_fail(env, how, stream)))
        else:
            await _read_then_fail(env, how, stream)
    raise ScenarioEnded("the block committed")


async def _read_then_fail(env: ExecEnv, how: str, stream: Any) -> None:
    from django.db import OperationalError, ProgrammingError

    from tests.support.executors.fakes import LostConnection

    async with stream as chunks:
        await anext(chunks)
        lost = how == "stream-body-error-close-lost"
        env.default.fail_next(
            "stream_close", LostConnection("gone") if lost else OperationalError("the close failed")
        )
        if how.startswith("chunk-"):
            env.default.fail_next("chunk", ProgrammingError("the chunk read failed"))
            await anext(chunks)
        raise ValueError("the body failed")


LEAKING_SCENARIO = "a-local-keeps-the-error"
"""Not an exit shape: a scenario whose own local keeps the error it raises, so that the probe's
check of a frame kept alive can be seen to fail (`tests/unit/support`)."""


async def _a_local_keeps_the_error(seen: dict[str, Any]) -> None:
    marker = _Marker()
    seen["ref"] = weakref.ref(marker)
    async with async_atomic():
        kept = ValueError("kept by a local of the frame that raises it")
        raise kept


def _exit_scenario(
    env: ExecEnv, monkeypatch: Any, how: str, seen: dict[str, Any]
) -> Coroutine[Any, Any, None]:
    from tests.support.executors.rollback_streams import drops_streams

    if how == LEAKING_SCENARIO:
        return _a_local_keeps_the_error(seen)
    if how.startswith("observed-"):
        run = _exit_scenario(env, monkeypatch, how.removeprefix("observed-"), seen)
        return _observed(run, seen["events"])
    if how.startswith("observer-aborts-"):
        return _observer_aborts(env, how, seen)
    if how.startswith(("stream-body-error-", "chunk-read-and-")):
        return _stream_left_with_an_error(env, how, seen)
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


_SCENARIO_BOUND = 5.0
"""Seconds a shape that is not cancelled may take: one that waits for a cancellation fails."""


class _Bound:
    """Cancel the current task once `_SCENARIO_BOUND` has passed, then again every 0.1 s, up to
    five times (as `_cancel_until_done`: a wait one cancellation ends, such as an exit's wait for
    another task's close, may be followed by another, the pin exit's), until `stop()`."""

    def __init__(self) -> None:
        self.fired = 0
        self._task = asyncio.current_task()
        self._loop = asyncio.get_running_loop()
        self._handle = self._loop.call_later(_SCENARIO_BOUND, self._fire)

    def _fire(self) -> None:
        assert self._task is not None
        self.fired += 1
        self._task.cancel()
        if self.fired < 5:
            self._handle = self._loop.call_later(0.1, self._fire)

    def stop(self) -> None:
        self._handle.cancel()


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
        "nested-exit-with-a-body-error-after-the-raw-pin",
        "nested-no-savepoint-exit-with-a-body-error-after-the-raw-pin",
        "generator-closed-after-the-raw-pin",
        "nested-exit-after-the-outer-and-the-raw-pin",
        "misordered-exit-after-the-outer-and-the-raw-pin",
    }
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
        "observer-aborts-at-commit": ObserverAbort,
        "observer-aborts-at-a-failed-commit": IntegrityError,  # the observer's is a note on it
        "observer-aborts-at-rollback": ObserverAbort,
        "stream-body-error-close-failed": ValueError,
        "stream-body-error-close-failed-caught": ScenarioEnded,
        "stream-body-error-close-lost": ValueError,
        "chunk-read-and-stream-close-failed": ProgrammingError,
        "nested-exit-with-a-body-error-after-the-raw-pin": ConcurrentQueryError,
        "nested-no-savepoint-exit-with-a-body-error-after-the-raw-pin": ConcurrentQueryError,
        "observed-nested-cancelled": asyncio.CancelledError,
    }


EXIT_ERRORS = _exit_errors()
EXIT_SHAPES = [pytest.param(how, error, id=how) for how, error in EXIT_ERRORS.items()]
EXIT_HOWS = list(EXIT_ERRORS)


@dataclass(frozen=True)
class ExitPath:
    """What an exit shape's scenario reached: a scenario helper that lost a step (its stream, its
    observer, its failure, an exit, its driver kind) shows another shape's path instead."""

    calls: tuple[str, ...]  # the driver calls recorded (one that failed is not)
    controls: tuple[str, ...]  # the transaction-control calls that reached the driver, failed too
    faults: tuple[str, ...] = ()  # the faults the driver raised: a stream close, a chunk, a control
    events: tuple[str, ...] = ()  # the observer events: "<name> <kind>[ <error type>]"
    notes: tuple[str, ...] = ()  # what the scenario's other exits raised, and what it counted
    raised_notes: tuple[str, ...] = ()  # the notes on the raised error
    cause: str | None = None  # the type of the raised error's `__cause__`
    context: tuple[str, ...] = ()  # the types along its `__context__` chain
    entered: bool = False  # the scenario reached the control call it fails or holds
    closer: bool = False  # another task ran a close of the block's stream
    drops: bool = False  # the driver's ROLLBACK discards open streams


_TX = ("query_started transaction", "query_finished transaction")
_QUERY = ("query_started query", "query_finished query")
_CLOSE_FAILED = "closing the stream also raised OperationalError('the close failed')"


def _exit_paths() -> dict[str, ExitPath]:
    # how the exit goes -> what its scenario reached (`ExitPath`)
    return {
        "broken": ExitPath(
            ("begin", "rollback"),
            ("begin",),
            raised_notes=("the transaction was broken by LostConnection('gone')",),
        ),
        "marked": ExitPath(("begin", "rollback"), ("begin", "rollback"), cause="ValueError"),
        "marked-no-cause": ExitPath(("begin", "rollback"), ("begin", "rollback")),
        "gave-up": ExitPath(
            ("begin", "stream", "rollback"), ("begin", "rollback"), closer=True, drops=True
        ),
        "misordered": ExitPath(
            ("begin", "savepoint", "rollback"),
            ("begin", "savepoint", "rollback"),
            notes=("inner: RuntimeError",),
        ),
        "misordered-rollback-failed": ExitPath(
            ("begin", "savepoint", "rollback"),
            ("begin", "savepoint", "rollback"),
            notes=("inner: RuntimeError",),
            faults=("control",),
            entered=True,
        ),
        "commit-failed": ExitPath(
            ("begin", "rollback"),
            ("begin", "commit", "rollback"),
            faults=("control",),
            entered=True,
        ),
        "commit-lost": ExitPath(
            ("begin", "rollback"), ("begin", "commit"), faults=("control",), entered=True
        ),
        "commit-observer-error": ExitPath(
            ("begin", "rollback"), ("begin", "commit"), faults=("control",), entered=True
        ),
        "rollback-failed": ExitPath(
            ("begin", "rollback"), ("begin", "rollback"), faults=("control",), entered=True
        ),
        "release-failed": ExitPath(
            ("begin", "savepoint", "rollback"),
            ("begin", "savepoint", "release_savepoint", "rollback"),
            faults=("control",),
            entered=True,
        ),
        "savepoint-rollback-failed": ExitPath(
            ("begin", "savepoint", "rollback"),
            ("begin", "savepoint", "rollback_to_savepoint", "rollback"),
            faults=("control",),
            entered=True,
        ),
        "nested-cancelled": ExitPath(
            ("begin", "savepoint", "rollback"),
            ("begin", "savepoint", "release_savepoint"),
            entered=True,
        ),
        "foreign-refused": ExitPath(
            ("begin", "rollback"), ("begin",), notes=("the owner's exit: RuntimeError",)
        ),
        "kept-inside-a-raw-pin": ExitPath(
            ("begin", "rollback"),
            ("begin", "commit"),
            notes=("kept in the slot: True",),
            faults=("control",),
            entered=True,
        ),
        "commit-close-failed": ExitPath(
            ("begin", "stream", "rollback"),
            ("begin", "rollback"),
            faults=("stream_close",),
            entered=True,
        ),
        "commit-close-lost": ExitPath(
            ("begin", "stream", "rollback"), ("begin",), faults=("stream_close",), entered=True
        ),
        "rollback-close-failed": ExitPath(
            ("begin", "stream", "rollback"),
            ("begin", "rollback"),
            faults=("stream_close",),
            entered=True,
        ),
        "release-close-failed": ExitPath(
            (
                "begin",
                "savepoint",
                "stream",
                "rollback_to_savepoint",
                "release_savepoint",
                "rollback",
            ),
            ("begin", "savepoint", "rollback_to_savepoint", "release_savepoint", "rollback"),
            faults=("stream_close",),
            entered=True,
        ),
        "commit-own-close-cancelled": ExitPath(
            ("begin", "stream", "rollback"), ("begin",), entered=True
        ),
        "commit-wait-cancelled": ExitPath(
            ("begin", "stream", "rollback"),
            ("begin",),
            context=("CancelledError",),
            entered=True,
            closer=True,
        ),
        "rollback-own-close-cancelled": ExitPath(
            ("begin", "stream", "rollback"), ("begin",), context=("ValueError",), entered=True
        ),
        "rollback-wait-cancelled": ExitPath(
            ("begin", "stream", "rollback"),
            ("begin",),
            context=("ValueError",),
            entered=True,
            closer=True,
        ),
        "release-wait-cancelled": ExitPath(
            ("begin", "savepoint", "stream", "rollback"),
            ("begin", "savepoint"),
            context=("CancelledError",),
            entered=True,
            closer=True,
        ),
        "savepoint-rollback-wait-cancelled": ExitPath(
            ("begin", "savepoint", "stream", "rollback"),
            ("begin", "savepoint"),
            context=("CancelledError", "ValueError"),
            entered=True,
            closer=True,
        ),
        "dropping-rollback-failed": ExitPath(
            ("begin", "stream", "rollback"),
            ("begin", "rollback"),
            faults=("control",),
            entered=True,
            drops=True,
        ),
        "dropping-rollback-interrupted": ExitPath(
            ("begin", "stream", "rollback"),
            ("begin", "rollback"),
            context=("ValueError",),
            entered=True,
            drops=True,
        ),
        "observed-commit-lost": ExitPath(
            ("begin", "rollback"),
            ("begin", "commit"),
            events=(*_TX, "query_started transaction", "query_finished transaction LostConnection"),
            faults=("control",),
            entered=True,
        ),
        "observed-rollback-failed": ExitPath(
            ("begin", "rollback"),
            ("begin", "rollback"),
            events=(
                *_TX,
                "query_started transaction",
                "query_finished transaction OperationalError",
            ),
            faults=("control",),
            entered=True,
        ),
        "observed-release-failed": ExitPath(
            ("begin", "savepoint", "rollback"),
            ("begin", "savepoint", "release_savepoint", "rollback"),
            events=_TX
            + _QUERY
            + ("query_started query", "query_finished query InterfaceError")
            + _TX,
            faults=("control",),
            entered=True,
        ),
        "observed-commit-close-failed": ExitPath(
            ("begin", "stream", "rollback"),
            ("begin", "rollback"),
            faults=("stream_close",),
            events=(*_TX, "query_started query", "query_finished query OperationalError", *_TX),
            entered=True,
        ),
        "exit-after-the-raw-pin": ExitPath(("begin", "rollback"), ("begin",)),
        "nested-exit-after-the-raw-pin": ExitPath(
            ("begin", "savepoint", "rollback"),
            ("begin", "savepoint"),
            notes=("nested: ConcurrentQueryError",),
        ),
        "generator-closed-after-the-raw-pin": ExitPath(
            ("begin", "rollback"), ("begin",), notes=("aclose(): None",)
        ),
        "nested-exit-after-the-outer-and-the-raw-pin": ExitPath(
            ("begin", "savepoint", "rollback"),
            ("begin", "savepoint"),
            notes=("outer: ConcurrentQueryError",),
        ),
        "misordered-exit-after-the-outer-and-the-raw-pin": ExitPath(
            ("begin", "savepoint", "savepoint", "rollback"),
            ("begin", "savepoint", "savepoint"),
            notes=("outer: ConcurrentQueryError", "inner: TransactionManagementError"),
        ),
        "dropping-commit-wait-cancelled": ExitPath(
            ("begin", "stream", "rollback"),
            ("begin", "rollback"),
            context=("CancelledError",),
            entered=True,
            closer=True,
            drops=True,
        ),
        "dropping-rollback-wait-cancelled": ExitPath(
            ("begin", "stream", "rollback"),
            ("begin", "rollback"),
            context=("ValueError",),
            entered=True,
            closer=True,
            drops=True,
        ),
        "dropping-release-wait-cancelled": ExitPath(
            ("begin", "savepoint", "stream", "rollback"),
            ("begin", "savepoint", "rollback"),
            context=("CancelledError",),
            entered=True,
            closer=True,
            drops=True,
        ),
        "dropping-savepoint-rollback-wait-cancelled": ExitPath(
            ("begin", "savepoint", "stream", "rollback"),
            ("begin", "savepoint", "rollback"),
            context=("CancelledError", "ValueError"),
            entered=True,
            closer=True,
            drops=True,
        ),
        "interceptor-swallows-a-failed-statement": ExitPath(
            ("begin", "commit"), ("begin", "commit"), notes=("driver calls of the statement: 1",)
        ),
        "interceptor-retries-a-failed-statement": ExitPath(
            ("begin", "fetch_all", "commit"),
            ("begin", "commit"),
            notes=("driver calls of the statement: 2",),
        ),
        "observed-chunk-read-failed": ExitPath(
            ("begin", "stream", "rollback"),
            ("begin", "rollback"),
            faults=("chunk",),
            events=(*_TX, "query_started query", "query_finished query ProgrammingError", *_TX),
        ),
        "observed-chunk-read-failed-caught": ExitPath(
            ("begin", "stream", "commit"),
            ("begin", "commit"),
            faults=("chunk",),
            events=(*_TX, "query_started query", "query_finished query ProgrammingError", *_TX),
        ),
        "observer-aborts-at-commit": ExitPath(
            ("begin", "commit"), ("begin", "commit"), events=_TX + _TX
        ),
        "observer-aborts-at-a-failed-commit": ExitPath(
            ("begin", "rollback"),
            ("begin", "commit", "rollback"),
            events=(
                *_TX,
                "query_started transaction",
                "query_finished transaction IntegrityError",
                *_TX,
            ),
            raised_notes=(
                "asyncopation: a query_finished observer also raised"
                " ObserverAbort('an observer stopped the COMMIT')",
            ),
            faults=("control",),
            entered=True,
        ),
        "observer-aborts-at-rollback": ExitPath(
            ("begin", "rollback"),
            ("begin",),
            events=(*_TX, "query_started transaction", "query_finished transaction ObserverAbort"),
            context=("ValueError",),
        ),
        "stream-body-error-close-failed": ExitPath(
            ("begin", "stream", "rollback"),
            ("begin", "rollback"),
            faults=("stream_close",),
            raised_notes=(_CLOSE_FAILED,),
        ),
        "stream-body-error-close-failed-caught": ExitPath(
            ("begin", "stream", "commit"),
            ("begin", "commit"),
            faults=("stream_close",),
            notes=("the stream: ValueError",),
        ),
        "stream-body-error-close-lost": ExitPath(
            ("begin", "stream", "rollback"),
            ("begin",),
            faults=("stream_close",),
            raised_notes=("closing the stream also raised LostConnection('gone')",),
        ),
        "chunk-read-and-stream-close-failed": ExitPath(
            ("begin", "stream", "rollback"),
            ("begin", "rollback"),
            faults=("chunk", "stream_close"),
            raised_notes=(_CLOSE_FAILED,),
        ),
        "nested-exit-with-a-body-error-after-the-raw-pin": ExitPath(
            ("begin", "savepoint", "rollback"),
            ("begin", "savepoint"),
            notes=("nested: ValueError",),
        ),
        "nested-no-savepoint-exit-with-a-body-error-after-the-raw-pin": ExitPath(
            ("begin", "rollback"), ("begin",), notes=("nested: ValueError",)
        ),
        "observed-nested-cancelled": ExitPath(
            ("begin", "savepoint", "rollback"),
            ("begin", "savepoint", "release_savepoint"),
            events=_TX + _QUERY + ("query_started query", "query_finished query CancelledError"),
            entered=True,
        ),
    }


EXIT_PATHS = _exit_paths()
EXIT_PATH_SHAPES = [pytest.param(how, path, id=how) for how, path in EXIT_PATHS.items()]


@dataclass(frozen=True)
class ExitFrame:
    alive: bool  # a local of the block's frame outlived the dropped error
    error_type: type[BaseException]
    error_text: str
    path: ExitPath
    gc_off: bool  # the cyclic GC was off at the check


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
    (`"interceptor-retries-a-failed-statement"`) a statement whose driver call failed. An
    observer raises a `BaseException` at a COMMIT's finished event (`"observer-aborts-at-commit"`),
    at a failed COMMIT's (`"observer-aborts-at-a-failed-commit"`) or at the started event of the
    ROLLBACK after a body error (`"observer-aborts-at-rollback"`). In the block, the body of
    `async with` on a stream raises and the stream's close then fails
    (`"stream-body-error-close-failed"`; `"stream-body-error-close-failed-caught"` catches the
    body's exception in the block) or loses the connection (`"stream-body-error-close-lost"`), or
    a chunk read fails and so does the close (`"chunk-read-and-stream-close-failed"`).
    `"exit-after-the-raw-pin"` leaves a block entered inside a raw `pin()` after that pin exited,
    `"nested-exit-after-the-raw-pin"` leaves a nested block with a savepoint there first,
    `"nested-exit-with-a-body-error-after-the-raw-pin"` and
    `"nested-no-savepoint-exit-with-a-body-error-after-the-raw-pin"` leave there first a nested
    block with or without a savepoint whose body raised,
    `"nested-exit-after-the-outer-and-the-raw-pin"` and
    `"misordered-exit-after-the-outer-and-the-raw-pin"` leave a nested block after the outermost
    one (the second out of nesting order), and `"generator-closed-after-the-raw-pin"` closes there
    an async generator stopped inside a block. A scenario whose own exits raise nothing that
    reaches it raises `ScenarioEnded` once they are done. Each shape is one of the exits ADR-0011
    Validation names."""
    seen: dict[str, Any] = {"entered": asyncio.Event(), "events": [], "notes": []}
    run = _exit_scenario(env, monkeypatch, how, seen)
    base = how.removeprefix("observed-")
    gc.collect()
    # Off until the check: a collection that allocations happen to trigger would free a frame a
    # reference cycle keeps, and hide the leak (the default thresholds are seldom reached in so
    # short a run, so that the shapes pass without it too; `ExitFrame.gc_off` pins that it is off
    # at the check).
    gc.disable()
    task: asyncio.Task[None] | None = None
    try:
        if base in _CANCELLED:
            task = asyncio.create_task(run)
            await asyncio.wait_for(seen["entered"].wait(), 5.0)
            error = await _cancel_until_done(task)
        else:
            bound = _Bound()
            try:
                error = await raised_by(run)
            finally:
                bound.stop()
            assert not bound.fired, f"{how!r} still waited after {_SCENARIO_BOUND} s"
        assert error is not None
        error_type, error_text = type(error), str(error)
        path = ExitPath(
            tuple(env.default.kinds()),
            tuple(env.default.control_calls),
            faults=tuple(env.default.faults_raised),
            events=tuple(seen["events"]),
            notes=tuple(seen["notes"]),
            raised_notes=tuple(getattr(error, "__notes__", ())),
            cause=_named(error.__cause__),
            context=_contexts(error),
            entered=seen["entered"].is_set(),
            closer="closer" in seen,
            drops=env.default.capabilities.rollback_discards_open_streams,
        )
        del error
        await asyncio.sleep(0)
        gc_off = not gc.isenabled()
        return ExitFrame(seen["ref"]() is not None, error_type, error_text, path, gc_off)
    finally:
        try:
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
        finally:
            gc.enable()  # also when the cleanup raised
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
    after_outer: tuple[bool, BaseException | None]  # (needs_rollback, rollback_exc) of the state
    after_nested: tuple[bool, BaseException | None]  # the same once the nested block was left


async def nested_block_left_after_the_outer_one_and_the_raw_pin(
    *, savepoint: bool
) -> LeftAfterThePin:
    """Inside a raw `pin()`, a block and a nested one (`savepoint`) are entered; the pin exits,
    then the outer block is left, then the nested one."""
    outer, nested = async_atomic(), async_atomic(savepoint=savepoint)
    async with pin(ALIAS) as executor:
        await outer.__aenter__()
        state = cast(Any, executor.transaction)
        await nested.__aenter__()
    outer_error = await raised_by(outer.__aexit__(None, None, None))
    after_outer = (state.needs_rollback, state.rollback_exc)
    nested_error = await raised_by(nested.__aexit__(None, None, None))
    return LeftAfterThePin(
        outer_error, nested_error, after_outer, (state.needs_rollback, state.rollback_exc)
    )


_BLOCK_NAMES = "ABCD"


async def blocks_left_after_the_pin_closed(
    *, empties: str, savepoints: str, order: str, body: str = ""
) -> dict[str, BaseException | None]:
    """Blocks A (outermost) to D are entered, each in the one before; `savepoints` gives each
    nested one, from B on, as `"s"` (with a savepoint) or `"-"` (without), so its length sets how
    many there are. The pin then closes: `empties` is `"raw-pin"` (they were entered inside a raw
    `pin()`, which exits) or `"refused-outer-exit"` (another task runs A's exit, which the owner
    check refuses; A is not left again). The blocks are then left in `order`: the first one named
    in `body` with a body error (`ValueError`), the others named there with that exception as it
    propagates out of their body. What each exit raised, by block name."""
    names = _BLOCK_NAMES[: len(savepoints) + 1]
    blocks = {"A": async_atomic()} | {
        name: async_atomic(savepoint=mark == "s")
        for name, mark in zip(names[1:], savepoints, strict=True)
    }
    errors: dict[str, BaseException | None] = {}
    if empties == "raw-pin":
        async with pin(ALIAS):
            for name in names:
                await blocks[name].__aenter__()
    else:
        for name in names:
            await blocks[name].__aenter__()
        refused = asyncio.create_task(blocks["A"].__aexit__(None, None, None))
        errors["A"] = await raised_by(refused)
        order = order.replace("A", "")
    propagating: BaseException | None = None
    for name in order:
        if name not in body:
            errors[name] = await raised_by(blocks[name].__aexit__(None, None, None))
        elif propagating is None:
            propagating = errors[name] = await raised_by(_leave_with_a_body_error(blocks[name]))
        else:
            errors[name] = await raised_by(_leave_raising(blocks[name], propagating))
    return errors


async def _leave_raising(block: Any, error: BaseException) -> None:
    """Leave `block` as `async with` does when `error` propagates out of its body."""
    if not await block.__aexit__(type(error), error, error.__traceback__):
        raise error

"""Pinned-executor scenarios of ADR-0001 Decision 7 (amended 2026-12-01, #7b PR 2a): how a
transaction with streams open ends on a driver that reports
`Capabilities.rollback_discards_open_streams` (the asyncmy driver) and on one that does not.

The fake driver records, at every transaction-control call, how many streams were still open and
whether a stream close held by another task had been released, so the order of ROLLBACK and the
stream closes is observable. Every function only *observes* and returns an outcome; the tests
assert.
"""

from __future__ import annotations

import asyncio
import gc
import traceback
from collections.abc import AsyncGenerator, Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import Any

from django.db import ProgrammingError

from asyncopation.testing.recording import DEFAULT_CAPABILITIES
from tests.support.aio import swallow_a_cancellation, wait_while_running, yield_to_the_loop
from tests.support.executors.fakes import ExecEnv, GatedDriver, Hold, LostConnection
from tests.support.executors.ops import kinds_of, raised_by
from tests.support.executors.scenarios import ALIAS, SELECT, executor_module
from tests.support.lifecycle.logs import LAZY_LOGGER as EXECUTOR_LOGGER
from tests.support.logs import captured_logs

# The executor's bound on waiting for another task's stream close while the owner is cancelled
# (`STREAM_CLOSE_WAIT`), lowered so that a scenario passes it quickly.
SHORT_WAIT = 0.05
# Long enough that an unbounded wait is still waiting after it (several times SHORT_WAIT).
WELL_PAST_THE_BOUND = 0.3


def drops_streams(driver: GatedDriver, *, drops: bool = True) -> None:
    """Make `driver` report `rollback_discards_open_streams` (before it is opened)."""
    driver._capabilities = replace(DEFAULT_CAPABILITIES, rollback_discards_open_streams=drops)


def shorten_the_wait(monkeypatch: Any, wait: float = SHORT_WAIT) -> None:
    monkeypatch.setattr(executor_module(), "STREAM_CLOSE_WAIT", wait)


def record_controls(
    driver: GatedDriver,
    hold: Hold | None = None,
    *,
    rollback_from: int = 2,
    passed: asyncio.Event | None = None,
    fail_rollback: bool = False,
    rollback_error: BaseException | None = None,
) -> list[tuple[int, bool]]:
    """At every transaction-control call: (streams still open, the held close released?). The
    `rollback_from`-th call and later ones are ROLLBACKs (BEGIN comes first): `passed` is set
    then, and the driver's ROLLBACK raises `rollback_error`, or `ProgrammingError("rollback
    failed")` with `fail_rollback`."""
    seen: list[tuple[int, bool]] = []
    error = ProgrammingError("rollback failed") if fail_rollback else rollback_error

    async def record() -> None:
        seen.append((driver.streams_open, hold is None or hold.event.is_set()))
        if len(seen) >= rollback_from:
            if passed is not None:
                passed.set()
            if error is not None:
                raise error

    driver.control_during = record
    return seen


@dataclass(frozen=True)
class RollbackOrder:
    error: BaseException | None
    kinds: list[str]
    at_controls: list[tuple[int, bool]]  # (streams open, held close released) per control call
    broken: bool
    in_transaction: bool
    busy_after: bool
    streams_open_after: int
    busy_at_stream_close: list[bool]


async def rollback_with_an_open_stream(
    env: ExecEnv,
    *,
    drops: bool,
    fail_rollback: bool = False,
    rollback_error: BaseException | None = None,
    close_error: BaseException | None = None,
) -> RollbackOrder:
    """BEGIN, enter a stream and read one chunk, then `rollback()` with the stream still open.
    With `fail_rollback`, the driver's ROLLBACK raises `ProgrammingError("rollback failed")`;
    `rollback_error` makes it raise that instead (a `CancelledError`: the ROLLBACK's I/O was
    cancelled). `busy_at_stream_close` is the executor's busy flag when the stream's close begins;
    `close_error` makes that close fail."""
    driver = env.default
    drops_streams(driver, drops=drops)
    driver.queue([(1,), (2,)])
    if close_error is not None:
        driver.fail_next("stream_close", close_error)
    at_controls = record_controls(
        driver, fail_rollback=fail_rollback, rollback_error=rollback_error
    )
    busy_at_close: list[bool] = []
    seen: dict[str, Any] = {}
    original_gate = driver.close_gate

    async def gate() -> None:
        busy_at_close.append(seen["executor"]._busy)
        await original_gate()

    driver.close_gate = gate  # type: ignore[method-assign]
    async with executor_module().pin(ALIAS) as executor:
        seen["executor"] = executor
        await executor.begin()
        stream = executor.stream(SELECT, None, 1)
        await stream.__aenter__()
        await anext(stream)
        error = await raised_by(executor.rollback())
        return RollbackOrder(
            error,
            kinds_of(driver),
            at_controls,
            executor.broken,
            executor._in_transaction,
            executor._busy,
            driver.streams_open,
            busy_at_close,
        )


@dataclass(frozen=True)
class CloseElsewhere:
    owner_error: BaseException | None
    kinds_before_release: list[str]
    at_controls: list[tuple[int, bool]]
    broken_before_release: bool
    step_error: BaseException | None  # what the owner's `step` raised (inside the block)
    closer_error: BaseException | None
    broken_after_step: bool
    in_transaction_after_step: bool
    statement_error: BaseException | None  # a statement right after the step (`then_statement`)
    owner_done_before_release: bool  # the owner had ended while the other close was still held
    broken_by_after_step: BaseException | None


async def _stream_closed_by_another_task(
    env: ExecEnv,
    *,
    step: str,
    cancel: str,
    drops: bool = True,
    settle: float = WELL_PAST_THE_BOUND,
    begin: bool = True,
    close_error: BaseException | None = None,
    then_statement: bool = False,
    fail_rollback: bool = False,
) -> CloseElsewhere:
    """A pinned stream whose close runs (held) in another task while the owner runs `step`
    (`rollback`, `close_streams` or `exit`, the pin exit) in a transaction.

    `cancel` is `"before"`: the owner is cancelled first and runs `step` while handling the
    cancellation (`cancelling() > 0`); `"twice"`: the same, and a second cancellation lands while
    `step` waits within the bound; `"twice-broken"`: the same, the executor having just been
    marked broken (another task's close lost the connection in the same loop step);
    `"before-closed"`: cancelled first, and `close()` gives up on the pin while `step` waits;
    `"during"`: the owner runs `step` and is cancelled while it waits; `"lost-then-cancelled"`:
    the same, the held close being released (and failing with `close_error`) in the same loop
    step just before; or `"never"`. Every
    cancellation lands after the owner reached its wait: with no I/O on the way, it gets there
    within a few loop iterations (`yield_to_the_loop`), and a cancellation that came too early
    would show (two cancellations delivered as one). The held
    close is released after `settle` seconds, or once a ROLLBACK has been passed, whichever comes
    first; `kinds_before_release` is the log at that moment. With `fail_rollback` the driver's
    ROLLBACK raises `ProgrammingError`."""
    driver = env.default
    drops_streams(driver, drops=drops)
    driver.disconnect_errors = (LostConnection,)
    driver.queue([(1,), (2,)])
    if close_error is not None:
        driver.fail_next("stream_close", close_error)
    hold = driver.hold_stream_closes()
    passed = asyncio.Event()
    at_controls = record_controls(
        driver, hold, rollback_from=2 if begin else 1, passed=passed, fail_rollback=fail_rollback
    )
    ready = asyncio.Event()
    seen: dict[str, Any] = {
        "step_error": None,
        "after": (False, False),
        "statement": None,
        "broken_by": None,
    }

    async def run_step(executor: Any) -> None:
        call = {"rollback": executor.rollback, "close_streams": executor.close_streams}.get(step)
        if call is None:
            return
        seen["step_error"] = error = await raised_by(call())
        seen["after"] = (executor.broken, executor._in_transaction)
        seen["broken_by"] = executor.broken_by
        if isinstance(error, asyncio.CancelledError):
            raise error  # a cancellation during the step ends the owner
        if then_statement:  # at once: the other task's close may still be under way
            seen["statement"] = await raised_by(executor.fetch_all(SELECT, None))

    async def owner() -> None:
        async with executor_module().pin(ALIAS) as executor:
            seen["executor"] = executor
            if begin:
                await executor.begin()
            stream = executor.stream(SELECT, None, 1)
            await stream.__aenter__()
            await anext(stream)
            seen["closer"] = asyncio.create_task(stream.close())
            await hold.wait_entered()
            if cancel in ("before", "twice", "twice-broken", "before-closed"):
                try:
                    ready.set()
                    await asyncio.sleep(3600)
                except asyncio.CancelledError:
                    await run_step(executor)
                    raise
            ready.set()
            await run_step(executor)
            if cancel in ("during", "lost-then-cancelled"):
                await asyncio.sleep(3600)

    task = asyncio.create_task(owner())

    async def is_ready() -> bool:
        return ready.is_set()

    await wait_while_running(task, is_ready, within=10.0)
    if cancel in ("before", "twice", "twice-broken", "before-closed"):
        task.cancel()
    if cancel in ("twice", "twice-broken", "before-closed"):
        await yield_to_the_loop()  # the owner now waits within the bound for the held close
        if cancel == "twice-broken":
            # the other task's close lost the connection in the same loop step (it marks the
            # executor broken), just before the second cancellation lands
            seen["executor"].broken = True
        if cancel == "before-closed":
            seen["executor"].mark_drivers_closed()  # close() gave up on the pin
        else:
            task.cancel()
    if cancel == "during":
        await yield_to_the_loop()  # the owner is now waiting for the held close
        task.cancel()
    if cancel == "lost-then-cancelled":
        await yield_to_the_loop()  # the owner is now waiting for the held close
        # The other task's close fails first (it lost the connection: broken), then the
        # cancellation reaches the owner's wait: a second failure that must not replace the first.
        hold.release()
        task.cancel()
    with suppress(TimeoutError):
        await asyncio.wait_for(passed.wait(), settle)
    kinds_before = kinds_of(driver)
    broken_before = seen["executor"].broken
    done_before = task.done()
    hold.release()
    owner_error = await raised_by(asyncio.wait_for(task, 5))
    closer_error = await raised_by(asyncio.wait_for(seen["closer"], 5))
    broken_after, in_transaction_after = seen["after"]
    return CloseElsewhere(
        owner_error,
        kinds_before,
        at_controls,
        broken_before,
        seen["step_error"],
        closer_error,
        broken_after,
        in_transaction_after,
        seen["statement"],
        done_before,
        seen["broken_by"],
    )


async def rollback_while_another_task_closes(
    env: ExecEnv,
    monkeypatch: Any,
    *,
    cancel: str,
    drops: bool = True,
    wait: float = SHORT_WAIT,
    settle: float = WELL_PAST_THE_BOUND,
    close_error: BaseException | None = None,
    fail_rollback: bool = False,
) -> CloseElsewhere:
    """`wait` is the executor's bound; the held close is released after `settle` seconds (before
    the bound when `settle < wait`); `close_error` makes that close fail."""
    shorten_the_wait(monkeypatch, wait)
    return await _stream_closed_by_another_task(
        env,
        step="rollback",
        cancel=cancel,
        drops=drops,
        settle=settle,
        close_error=close_error,
        fail_rollback=fail_rollback,
    )


async def close_streams_while_another_task_closes(
    env: ExecEnv,
    monkeypatch: Any,
    *,
    cancel: str,
    wait: float = SHORT_WAIT,
    settle: float = WELL_PAST_THE_BOUND,
    begin: bool = True,
    then_statement: bool = False,
    close_error: BaseException | None = None,
    fail_rollback: bool = False,
) -> CloseElsewhere:
    shorten_the_wait(monkeypatch, wait)
    return await _stream_closed_by_another_task(
        env,
        step="close_streams",
        cancel=cancel,
        settle=settle,
        begin=begin,
        then_statement=then_statement,
        close_error=close_error,
        fail_rollback=fail_rollback,
    )


@dataclass(frozen=True)
class ReRaisedBody:
    error: BaseException | None
    notes: list[str]


async def close_that_re_raises_the_body_s_exception(env: ExecEnv) -> ReRaisedBody:
    """A driver whose stream `__aexit__` re-raises the body's own exception (instead of returning
    False): the body's exception propagates as itself, with no note."""
    driver = env.default
    driver.queue([(1,), (2,)])

    class ReRaising:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        async def __aenter__(self) -> Any:
            return await self._inner.__aenter__()

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            await self._inner.__aexit__(exc_type, exc, tb)
            if exc is not None:
                raise exc

    async with executor_module().pin(ALIAS) as executor:
        connection = executor._connection
        original = connection.stream
        connection.stream = lambda *args: ReRaising(original(*args))

        async def body() -> None:
            async with executor.stream(SELECT, None, 1) as stream:
                await anext(stream)
                raise ValueError("boom")

        error = await raised_by(body())
    return ReRaisedBody(error, list(getattr(error, "__notes__", [])))


async def rollback_from_another_task(env: ExecEnv) -> BaseException | None:
    """The owner keeps a stream open in a transaction; another task calls `rollback()` on its
    executor (the passthrough still runs the owner check)."""
    driver = env.default
    drops_streams(driver)
    driver.queue([(1,), (2,)])
    async with executor_module().pin(ALIAS) as executor:
        await executor.begin()
        stream = executor.stream(SELECT, None, 1)
        await stream.__aenter__()
        await anext(stream)
        error = await raised_by(asyncio.create_task(executor.rollback()))
        await executor.rollback()
        return error


async def pin_exit_while_another_task_closes(
    env: ExecEnv, monkeypatch: Any, *, cancel: str = "before"
) -> CloseElsewhere:
    """The owner, cancelled, leaves the pin while another task's close is held: the pin exit
    (`_invalidate`) waits for it however long it takes and passes nothing through; with
    `cancel="twice"` a second cancellation lands during that wait and ends it (the driver's return
    of the connection then copes with the close still under way, ADR-0003 Decision 5 (e))."""
    shorten_the_wait(monkeypatch)
    return await _stream_closed_by_another_task(env, step="exit", cancel=cancel)


@dataclass(frozen=True)
class FailedBodyClose:
    error: BaseException | None
    notes: list[str]
    broken: bool
    statement_error: BaseException | None  # a statement in the block after the close
    debug_logs: list[str]  # what the executor logged at DEBUG
    broken_by_after_exit: BaseException | None  # once the pin exited


async def failed_body_and_failing_close(
    env: ExecEnv, *, body: str, close_error: BaseException
) -> FailedBodyClose:
    """A pinned stream whose body fails and whose close then fails with `close_error`. `body` is
    `"exception"` (`ValueError("boom")`), `"cancelled"` (the body raises `CancelledError`),
    `"base"` (the body raises a `BaseException` that is neither, as `KeyboardInterrupt` is),
    `"generator"` (an async generator holding the stream is closed with `aclose()`),
    `"generator-cancelling"` (the same `aclose()` in a task that is being cancelled, as
    `contextlib.aclosing` does while a cancellation propagates) or `"generator-elsewhere"` (the
    same `aclose()` in another task, as the loop's finalizer runs it)."""
    driver = env.default
    driver.disconnect_errors = (LostConnection,)
    driver.queue([(1,), (2,)])
    driver.fail_next("stream_close", close_error)
    seen: dict[str, Any] = {}

    async def holder(executor: Any) -> AsyncGenerator[Any]:
        async with executor.stream(SELECT, None, 1) as stream:
            async for chunk in stream:
                yield chunk

    async def cancelling_aclose(generator: Any) -> BaseException | None:
        await swallow_a_cancellation()  # the task stays cancelling()
        return await raised_by(generator.aclose())

    with captured_logs(EXECUTOR_LOGGER) as records:
        async with executor_module().pin(ALIAS) as executor:
            await executor.begin()
            await _fail_the_body(executor, body, seen, holder, cancelling_aclose)
            broken = executor.broken
            statement_error = await raised_by(executor.fetch_all(SELECT, None))
            await raised_by(executor.rollback())
    broken_by_after_exit = executor.broken_by
    error = seen["error"]
    return FailedBodyClose(
        error,
        list(getattr(error, "__notes__", [])),
        broken,
        statement_error,
        [r.getMessage() for r in records if r.levelname == "DEBUG"],
        broken_by_after_exit,
    )


@dataclass(frozen=True)
class BodyTraceback:
    frames: list[str]  # the names of the frames on the body's exception's traceback
    notes: list[str]


async def body_error_traceback(env: ExecEnv, *, close_fails: bool) -> BodyTraceback:
    """Inside a `begin()` transaction, the body of `async with` on a pinned stream calls a
    function that raises; the stream's close then succeeds or fails (`close_fails`, noted on the
    body's exception, ADR-0001 Decision 7 (5)). The body's exception as it leaves `async with`."""
    driver = env.default
    driver.queue([(1,), (2,)])

    async def body(executor: Any) -> None:
        async with executor.stream(SELECT, None, 1) as stream:
            await anext(stream)
            if close_fails:
                driver.fail_next("stream_close", ProgrammingError("close failed"))
            _raise_the_body_error()

    async with executor_module().pin(ALIAS) as executor:
        await executor.begin()
        error = await raised_by(body(executor))
        await raised_by(executor.rollback())
    assert error is not None
    frames = [frame.name for frame in traceback.extract_tb(error.__traceback__)]
    return BodyTraceback(frames, list(getattr(error, "__notes__", [])))


def _raise_the_body_error() -> None:
    raise ValueError("boom")


class BodyStop(BaseException):
    """A body's `BaseException` that is neither an `Exception` nor a `CancelledError`."""


_BODY_ERRORS: dict[str, Callable[[], BaseException]] = {
    "exception": lambda: ValueError("boom"),
    "cancelled": asyncio.CancelledError,
    "base": lambda: BodyStop("stop"),
}


async def _fail_the_body(
    executor: Any, body: str, seen: dict[str, Any], holder: Any, cancelling_aclose: Any
) -> None:
    """Run the failing `body` of `failed_body_and_failing_close`; its error goes to `seen`."""
    if body in _BODY_ERRORS:
        raised = _BODY_ERRORS[body]()

        async def failing_body() -> None:
            async with executor.stream(SELECT, None, 1) as stream:
                await anext(stream)
                raise raised

        seen["error"] = await raised_by(failing_body())
        return
    generator = holder(executor)
    await anext(generator)
    if body == "generator":
        seen["error"] = await raised_by(generator.aclose())
    elif body == "generator-cancelling":
        # a task of its own stays cancelling(); it returns what aclose() raised
        seen["error"] = await asyncio.create_task(cancelling_aclose(generator))
    else:  # another task, not the owner
        seen["error"] = await raised_by(asyncio.create_task(generator.aclose()))


async def _holder(executor: Any) -> AsyncGenerator[Any]:
    """An async generator holding a stream of `executor`."""
    async with executor.stream(SELECT, None, 1) as stream:
        async for chunk in stream:
            yield chunk


async def _let_the_loop_finalize() -> None:
    """Collect dropped async generators and the finished tasks that closed them, so the loop's
    finalizer runs and an exception nobody retrieved reaches the loop's exception handler."""
    gc.collect()
    await yield_to_the_loop(10)
    gc.collect()
    await yield_to_the_loop()


@dataclass(frozen=True)
class LoopFinalizer:
    loop_errors: list[str]  # what reached the loop's exception handler
    broken: bool


async def stream_closed_by_the_loop_finalizer(
    env: ExecEnv, *, close_error: BaseException, begin: bool
) -> LoopFinalizer:
    """An async generator holding a pinned stream (after BEGIN with `begin`) is dropped without
    `aclose()`: the loop's async-generator finalizer closes it in a task nobody awaits, and the
    stream's close fails with `close_error`."""
    driver = env.default
    driver.disconnect_errors = (LostConnection,)
    driver.queue([(1,), (2,)])
    driver.fail_next("stream_close", close_error)
    loop = asyncio.get_running_loop()
    handled: list[str] = []
    await _let_the_loop_finalize()  # what earlier tests left goes to the handler already there
    previous = loop.get_exception_handler()
    loop.set_exception_handler(
        lambda _loop, context: handled.append(repr(context.get("exception")))
    )
    try:
        async with executor_module().pin(ALIAS) as executor:
            if begin:
                await executor.begin()
            generator = _holder(executor)
            await anext(generator)
            del generator  # no aclose(): the loop's finalizer closes it
            await _let_the_loop_finalize()
            broken = executor.broken
            await raised_by(executor.rollback())
        await _let_the_loop_finalize()
    finally:
        loop.set_exception_handler(previous)
    return LoopFinalizer(handled, broken)


@dataclass(frozen=True)
class LoopFinalizerAfterALeftover:
    loop_errors: list[str]  # what the scenario reports as reaching the loop's handler
    earlier_handler: list[str]  # what reached the handler installed before the scenario
    handler_restored: bool


async def loop_finalizer_after_an_unretrieved_task_error(
    env: ExecEnv,
) -> LoopFinalizerAfterALeftover:
    """`stream_closed_by_the_loop_finalizer` (a close that breaks the transaction) run right after
    a task whose error nobody retrieved was dropped, as an earlier test may leave one: the task is
    in a reference cycle, so only the cyclic GC reports it, and that may happen inside the
    scenario. Our own handler is installed around it."""
    loop = asyncio.get_running_loop()
    earlier: list[str] = []

    def handler(_loop: Any, context: dict[str, Any]) -> None:
        earlier.append(repr(context.get("exception")))

    previous = loop.get_exception_handler()
    loop.set_exception_handler(handler)
    try:
        await _leave_an_unretrieved_task_error()
        outcome = await stream_closed_by_the_loop_finalizer(
            env, close_error=LostConnection("gone"), begin=True
        )
        restored = loop.get_exception_handler() is handler
    finally:
        loop.set_exception_handler(previous)
    return LoopFinalizerAfterALeftover(outcome.loop_errors, earlier, restored)


async def _leave_an_unretrieved_task_error() -> None:
    holder: dict[str, Any] = {}

    async def fail() -> None:
        holder["task"] = asyncio.current_task()  # task -> error -> frame -> holder -> task
        raise RuntimeError("left by an earlier test")

    await asyncio.wait([asyncio.create_task(fail())])


def frame_locals_holding(error: BaseException) -> list[str]:
    """`function.local` for every local of a frame on `error`'s traceback that still refers to
    `error`, itself or as an item of a list or tuple (a cycle that keeps the error, its traceback
    and those frames until the cyclic GC)."""
    held: list[str] = []
    frames: list[Any] = []  # a frame that raised the error again is on the traceback twice
    tb = error.__traceback__
    while tb is not None:
        if all(frame is not tb.tb_frame for frame in frames):
            frames.append(tb.tb_frame)
        tb = tb.tb_next
    for frame in frames:
        held.extend(
            f"{frame.f_code.co_name}.{name}"
            for name, value in frame.f_locals.items()
            if _refers_to(value, error)
        )
    return held


def _refers_to(value: Any, error: BaseException) -> bool:
    if value is error:
        return True
    return isinstance(value, (list, tuple)) and any(item is error for item in value)


def _raise_from_a_list() -> None:
    errors = [ValueError("kept in a list")]  # the frame keeps the error through the list
    raise errors[0]


def _raise_from_a_tuple() -> None:
    errors = (ValueError("kept in a tuple"),)
    raise errors[0]


def _raise_beside_a_list_of_other_errors() -> None:
    others = [ValueError("another error")]  # a list that does not hold the raised error
    raise ValueError(f"raised beside {len(others)} other error")


def _raise_holding(error: BaseException) -> None:
    held = error  # a second local that refers to the error it raises
    raise held


def _raise_through() -> None:
    _raise_holding(ValueError("held deeper"))  # this frame keeps nothing; the deeper one does


def _raise_clean() -> None:
    raise ValueError("no local refers to me")


def _hold_and_raise_again() -> None:
    try:
        _raise_clean()
    except ValueError as error:
        kept = error  # an outer frame keeps the error it raises again; the inner one keeps none
        raise kept from None


def _caught(raiser: Callable[[], None]) -> BaseException:
    try:
        raiser()
    except ValueError as caught:
        return caught  # `caught` is deleted as the except clause ends: this frame keeps nothing
    raise AssertionError("the case raised nothing")


def _caught_and_kept(raiser: Callable[[], None]) -> BaseException:
    try:
        raiser()
    except ValueError as caught:
        kept = caught  # the first frame of the traceback keeps the error
        return kept
    raise AssertionError("the case raised nothing")


def frame_locals_holding_case(case: str) -> list[str]:
    """`frame_locals_holding` of an error raised by `_raise_holding` (`"holding"`), by it one
    call deeper (`"deeper"`), by a raise that keeps no local (`"clean"`), kept and raised again by
    an outer frame (`"raised-again"`), kept by the frame that caught it, the first of its
    traceback (`"kept-by-the-catcher"`), kept in a list (`"in-a-list"`) or a tuple
    (`"in-a-tuple"`), or raised beside a list of other errors (`"other-errors-in-a-list"`)."""
    raisers: dict[str, Callable[[], None]] = {
        "holding": lambda: _raise_holding(ValueError("held")),
        "deeper": _raise_through,
        "clean": _raise_clean,
        "raised-again": _hold_and_raise_again,
        "kept-by-the-catcher": _raise_clean,
        "in-a-list": _raise_from_a_list,
        "in-a-tuple": _raise_from_a_tuple,
        "other-errors-in-a-list": _raise_beside_a_list_of_other_errors,
    }
    catcher = _caught_and_kept if case == "kept-by-the-catcher" else _caught
    return frame_locals_holding(catcher(raisers[case]))


async def frames_holding_the_wait_bound_error(env: ExecEnv, monkeypatch: Any) -> list[str]:
    """`close_streams()` of a cancelled owner gives up waiting for another task's stream close:
    the frames on the raised error's traceback that still hold it in a local."""
    outcome = await close_streams_while_another_task_closes(env, monkeypatch, cancel="before")
    assert outcome.step_error is not None  # the documented wait-bound error (tested elsewhere)
    return frame_locals_holding(outcome.step_error)


async def pin_exit_whose_stream_close_loses_the_connection(env: ExecEnv) -> tuple[Any, Any]:
    """BEGIN and a stream left open when the pin exits; the pin exit's close of that stream loses
    the connection: (what the pin exit raised, the executor's `broken_by` after it)."""
    driver = env.default
    driver.disconnect_errors = (LostConnection,)
    driver.queue([(1,), (2,)])
    driver.fail_next("stream_close", LostConnection("gone"))
    seen: dict[str, Any] = {}

    async def block() -> None:
        async with executor_module().pin(ALIAS) as executor:
            seen["executor"] = executor
            await executor.begin()
            stream = executor.stream(SELECT, None, 1)
            await stream.__aenter__()
            await anext(stream)

    error = await raised_by(block())
    return error, seen["executor"].broken_by

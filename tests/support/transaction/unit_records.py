"""Scenarios of ``async_atomic`` blocks left in another task or out of nesting order, over the gated
recording drivers of ``execenv`` (ADR-0011 Decisions 5 and 6, amended 2026-11-30).

Each function only observes and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import gc
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from typing import Any

from asyncopation.connection import registry
from asyncopation.connection.executor import PinnedExecutor, current_executor
from asyncopation.transaction import async_atomic, on_commit
from asyncopation.transaction.atomic import AsyncAtomic
from tests.support.executors.fakes import ExecEnv
from tests.support.executors.ops import yield_once
from tests.support.transaction.unit_atomic import ALIAS, SELECT, kinds, logged, notes_of
from tests.support.transaction.unit_script import raised_by

SETTLE_ROUNDS = 200
"""The most rounds ``settle`` runs before it gives up (the caller's assertion then fails on the
state it observes)."""


async def settle(until: Callable[[], bool], rounds: int = SETTLE_ROUNDS) -> bool:
    """Collect garbage and let the loop run the async-generator finalizers it scheduled (each
    ``aclose()`` runs in a task of its own), round after round until ``until()`` holds - at most
    ``rounds`` times. Deterministic (no clock); whether the condition was reached."""
    for _ in range(rounds):
        gc.collect()
        await asyncio.sleep(0)
        if until():
            return True
    return False


def in_flight_is(count: int) -> Callable[[], bool]:
    """``registry.in_flight(ALIAS) == count`` (a ``settle`` condition)."""
    return lambda: registry.in_flight(ALIAS) == count


class LoopErrors:
    """The contexts the running loop's exception handler received (a finalizer's error lands
    there), restored on ``close()``."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.previous = self.loop.get_exception_handler()
        self.contexts: list[dict[str, Any]] = []
        self.loop.set_exception_handler(lambda _loop, context: self.contexts.append(context))

    @property
    def exceptions(self) -> list[BaseException | None]:
        return [context.get("exception") for context in self.contexts]

    def close(self) -> None:
        self.loop.set_exception_handler(self.previous)


async def _rows(block: Any) -> AsyncGenerator[int]:
    async with block:
        yield 1
        yield 2


async def _rows_through_an_exit_stack(block: Any) -> AsyncGenerator[int]:
    """Like ``_rows``, the block entered indirectly: ``AsyncExitStack.enter_async_context``."""
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(block)
        yield 1
        yield 2


# -- a shared instance finalized in another task (B1) -----------------------------------------
@dataclass(frozen=True)
class SharedFinalized:
    victim_error: BaseException | None
    victim_logged: list[tuple[str, str | None]]
    finalizer_errors: list[BaseException | None]
    in_flight: int


async def shared_generator_finalized_during_another_block(
    env: ExecEnv, how: str
) -> SharedFinalized:
    """Task ``victim`` runs a block on the shared instance ``X``; meanwhile a consumer task takes
    one row of a generator that holds a block on ``X`` too and ends (``how``: ``"anext"`` leaves
    with the generator dropped, ``"break"`` breaks an ``async for``), so the loop finalizes the
    generator in a new task. The victim then writes again and exits."""
    shared = async_atomic()
    started, proceed = asyncio.Event(), asyncio.Event()

    async def victim() -> None:
        async with shared:
            await current_executor(ALIAS).execute("INSERT victim-1", None)
            started.set()
            await proceed.wait()
            await current_executor(ALIAS).execute("INSERT victim-2", None)

    async def consumer() -> None:
        if how == "anext":
            await _rows(shared).__anext__()
        else:
            async for _row in _rows(shared):
                break

    errors = LoopErrors()
    try:
        running = asyncio.create_task(victim())
        await started.wait()
        await asyncio.create_task(consumer())
        await settle(in_flight_is(1))  # the consumer's pin is returned
        proceed.set()
        victim_error = await raised_by(running)
        await settle(in_flight_is(0))
    finally:
        errors.close()
    # The log is shared by both connections: the victim's writes and the one COMMIT are its own.
    victim_kinds = [entry for entry in logged(env) if entry[0] in ("execute", "commit")]
    return SharedFinalized(victim_error, victim_kinds, errors.exceptions, registry.in_flight(ALIAS))


@dataclass(frozen=True)
class SharedRefused:
    error: BaseException | None
    owner_kinds: list[str]
    in_flight: int


async def shared_instance_exited_from_another_task_with_one_record(env: ExecEnv) -> SharedRefused:
    """``X`` was entered twice (and exited once): its one open record is not used by an exit from
    a task that has none; the owner then exits normally."""
    shared = async_atomic()
    async with shared:
        pass
    await shared.__aenter__()
    error = await raised_by(asyncio.create_task(shared.__aexit__(None, None, None)))
    await shared.__aexit__(None, None, None)
    return SharedRefused(error, kinds(env), registry.in_flight(ALIAS))


async def once_entered_instance_exited_after_its_owner_ended(env: ExecEnv) -> SharedRefused:
    """A fresh instance entered by a task that then ended (its record survives while the task
    object lives); the exit in another task uses that record."""
    block = async_atomic()
    owner = asyncio.create_task(block.__aenter__())
    await owner
    error = await raised_by(asyncio.create_task(block.__aexit__(None, None, None)))
    del owner
    return SharedRefused(error, kinds(env), registry.in_flight(ALIAS))


# -- an exit without any record (m1) ----------------------------------------------------------
async def exit_without_a_record(with_exception: bool) -> tuple[Any, BaseException | None]:
    """``__aexit__`` of an instance that was never entered: what it returned, what it raised."""
    block = async_atomic()
    error = ValueError("block failed")
    returned: list[Any] = []

    async def leave() -> None:
        if with_exception:
            returned.append(await block.__aexit__(ValueError, error, None))
        else:
            returned.append(await block.__aexit__(None, None, None))

    raised = await raised_by(leave())
    return (returned[0] if returned else None), raised


@dataclass(frozen=True)
class Collected:
    finalizer_errors: list[BaseException | None]
    kinds: list[str]
    in_flight: int
    released: list[bool]
    close_error: BaseException | None = None
    """What closing the generator (in a task without a record of its instance) raised."""


async def generator_finalized_after_its_task_was_collected(env: ExecEnv) -> Collected:
    """A request-like task breaks out of ``async for`` over a generator holding a fresh block and
    ends; nothing keeps the task, so its record is gone when the loop finalizes the generator."""

    async def handler() -> None:
        async for _row in _rows(async_atomic()):
            break

    errors = LoopErrors()
    try:
        finished = asyncio.Event()
        task = asyncio.create_task(handler())
        task.add_done_callback(lambda _task: finished.set())
        del task
        await finished.wait()
        await settle(in_flight_is(0))
    finally:
        errors.close()
    return Collected(errors.exceptions, kinds(env), registry.in_flight(ALIAS), env.default.released)


# -- a record kept alive by its rollback_exc (m2) ---------------------------------------------
async def shared_block_abandoned_with_a_rollback_exc(env: ExecEnv, kind: str) -> Collected:
    """A generator on the shared ``X`` catches a failing inner ``savepoint=False`` block (``kind``:
    ``"timeout"`` - an ``asyncio.timeout`` expiring - or ``"value"``) so that ``rollback_exc`` is
    set, yields, and is closed in another task while a second task holds a block on ``X``."""
    shared = async_atomic()
    started, proceed = asyncio.Event(), asyncio.Event()

    async def fail() -> None:
        if kind == "timeout":
            async with asyncio.timeout(0):
                await asyncio.sleep(1)
        raise ValueError("plain")

    async def generator() -> AsyncIterator[int]:
        async with shared:
            await raised_by(_inside(async_atomic(savepoint=False), fail()))
            yield 1

    async def other() -> None:
        async with shared:
            started.set()
            await proceed.wait()

    kept: list[Any] = []

    async def consumer() -> None:
        rows = generator()
        await rows.__anext__()
        kept.append(rows)

    errors = LoopErrors()
    try:
        running = asyncio.create_task(other())
        await started.wait()
        await asyncio.create_task(consumer())
        close_error = await raised_by(kept.pop().aclose())
        proceed.set()
        await running
        del running
        await settle(in_flight_is(0))
    finally:
        errors.close()
    return Collected(
        errors.exceptions, kinds(env), registry.in_flight(ALIAS), env.default.released, close_error
    )


async def _inside(block: Any, work: Any) -> None:
    async with block:
        await work


# -- blocks exited out of nesting order (B2) --------------------------------------------------
@dataclass(frozen=True)
class OutOfOrder:
    error: BaseException | None
    kinds: list[str]
    hooks: list[str]
    in_flight: int
    released: list[bool]
    close_error: BaseException | None
    """What closing the generator afterwards raised (its block exits then)."""
    kinds_after_close: list[str]


async def outer_block_around_a_broken_async_for(env: ExecEnv, raises: bool) -> OutOfOrder:
    """``async with async_atomic(): ... async for row in rows(): break`` where ``rows()`` yields
    inside its own block; ``raises``: the outer block then raises ``ValueError``. The generator is
    closed (in this task) after the outer block."""
    hooks: list[str] = []
    rows = _rows(async_atomic())

    async def body() -> None:
        async with async_atomic():
            await current_executor(ALIAS).execute("INSERT a", None)
            await on_commit(lambda: hooks.append("committed"))
            async for _row in rows:
                break
            if raises:
                raise ValueError("block failed")

    error = await raised_by(body())
    before = kinds(env)
    close_error = await raised_by(rows.aclose())
    return OutOfOrder(
        error,
        before,
        hooks,
        registry.in_flight(ALIAS),
        env.default.released,
        close_error,
        kinds(env),
    )


@dataclass(frozen=True)
class NestedOutOfOrder:
    middle_error: BaseException | None
    after: BaseException | None
    """What a statement of the outer block raised after the middle block's exit."""
    outer_error: BaseException | None
    kinds: list[str]
    in_flight: int
    close_error: BaseException | None
    """What closing the generator inside the outer block (after the middle block's exit) raised."""
    kinds_after_close: list[str]
    """Logged right after that close, the outer block still open."""


async def nested_block_exited_before_its_inner_one(env: ExecEnv) -> NestedOutOfOrder:
    """outer { middle { take one row of a generator holding a block } } - the middle block exits
    while the generator's block is still open; the outer block catches its error, runs a
    statement, closes the generator and exits normally."""
    seen: list[BaseException | None] = []

    async def middle(rows: AsyncIterator[int]) -> None:
        async with async_atomic():
            await rows.__anext__()

    async def outer() -> None:
        async with async_atomic():
            rows = _rows(async_atomic())
            seen.append(await raised_by(middle(rows)))
            seen.append(await raised_by(current_executor(ALIAS).fetch_all(SELECT, None)))
            seen.append(await raised_by(rows.aclose()))
            after_close.extend(kinds(env))

    after_close: list[str] = []
    outer_error = await raised_by(outer())
    return NestedOutOfOrder(
        seen[0], seen[1], outer_error, kinds(env), registry.in_flight(ALIAS), seen[-1], after_close
    )


@dataclass(frozen=True)
class OuterLeftOpen:
    middle_error: BaseException | None
    outer_error: BaseException | None
    kinds: list[str]
    in_flight: int
    released: list[bool]
    close_error: BaseException | None
    """What closing the generator after the outer block raised."""
    kinds_after_close: list[str]


async def outer_block_left_while_the_generator_is_still_open(env: ExecEnv) -> OuterLeftOpen:
    """outer { middle { take one row of a generator holding a block } } - the middle block exits
    while the generator's block is still open (its ``RuntimeError`` is caught); the outer block
    then exits normally with the generator still suspended, and the generator is closed (in this
    task) afterwards."""
    seen: list[BaseException | None] = []
    rows = _rows(async_atomic())

    async def middle() -> None:
        async with async_atomic():
            await rows.__anext__()

    async def outer() -> None:
        async with async_atomic():
            seen.append(await raised_by(middle()))

    outer_error = await raised_by(outer())
    before = kinds(env)
    in_flight, released = registry.in_flight(ALIAS), list(env.default.released)
    close_error = await raised_by(rows.aclose())
    return OuterLeftOpen(seen[0], outer_error, before, in_flight, released, close_error, kinds(env))


@dataclass(frozen=True)
class SharedAroundItsGenerator:
    error: BaseException | None
    """What the outer block raised."""
    kinds: list[str]
    """Logged once the outer block was left (the generator still open or already finalized)."""
    in_flight: int
    released: list[bool]
    close_error: BaseException | None
    """What closing the generator afterwards raised (``None`` for a dropped generator)."""
    kinds_after_close: list[str]
    in_flight_after_close: int
    finalizer_errors: list[BaseException | None]
    """What the loop's exception handler received (the finalizer of a dropped generator)."""
    finalized: bool | None
    """``"gc"``: whether the loop's finalizer reported within ``settle`` (``None`` for
    ``"aclose"``)."""


async def shared_instance_around_its_own_generator(
    env: ExecEnv, how: str
) -> SharedAroundItsGenerator:
    """``async with S: write; async for _ in rows(): break`` where ``rows()`` enters the same
    shared instance ``S`` in the same task and yields inside it: the outer exit must leave the
    outer record (out of nesting order), not the generator's (ADR-0011 Decisions 5 and 6).
    ``how``: ``"aclose"`` - the generator is kept and closed in this task after the outer block -
    or ``"gc"`` - it is dropped at the break and finalized by the loop while the outer block is
    still open."""
    shared = async_atomic()
    kept: list[AsyncGenerator[int]] = []
    finalized: list[bool] = []
    errors = LoopErrors()

    async def body() -> None:
        async with shared:
            await current_executor(ALIAS).execute("INSERT outer", None)
            if how == "aclose":
                kept.append(_rows(shared))
                async for _row in kept[0]:
                    break
            else:
                async for _row in _rows(shared):
                    break
                # the loop ran its finalizer (an exit in a task of its own: refused, shared)
                finalized.append(await settle(lambda: bool(errors.contexts)))

    try:
        error = await raised_by(body())
        before = kinds(env)
        in_flight, released = registry.in_flight(ALIAS), list(env.default.released)
        close_error = await raised_by(kept[0].aclose()) if kept else None
        await settle(in_flight_is(0))
    finally:
        errors.close()
    return SharedAroundItsGenerator(
        error,
        before,
        in_flight,
        released,
        close_error,
        kinds(env),
        registry.in_flight(ALIAS),
        errors.exceptions,
        finalized[0] if finalized else None,
    )


# -- the records of a shared instance follow its tasks (Decision 5) ---------------------------
@dataclass(frozen=True)
class DoneOwner:
    records_while_running: int
    """Records of the shared instance while the owner task still held its block open."""
    records_once_done: int
    """Records once the owner task was done (still referenced; no further entry or exit)."""
    owner_done: bool
    in_flight: int
    """Registry units in flight once the owner task was dropped and its pin finalized."""


async def shared_record_of_a_done_owner(env: ExecEnv) -> DoneOwner:
    """A task enters the instance ``X`` twice - once left, then a block left open - and finishes;
    the task stays referenced, so only ``X``'s done callback can drop its record. Afterwards the
    task is dropped and the loop finalizes the open pin."""
    shared = async_atomic()
    entered, proceed = asyncio.Event(), asyncio.Event()

    async def owner() -> None:
        async with shared:
            pass
        await shared.__aenter__()
        entered.set()
        await proceed.wait()

    running = asyncio.create_task(owner())
    await entered.wait()
    while_running = records_of(shared)
    proceed.set()
    await running
    await yield_once()  # the loop runs the task's done callbacks
    once_done, done = records_of(shared), running.done()
    del running
    await settle(in_flight_is(0))
    return DoneOwner(while_running, once_done, done, registry.in_flight(ALIAS))


@dataclass(frozen=True)
class BesideADoneTask:
    error: BaseException | None
    """What leaving the block raised."""
    logged: list[tuple[str, str | None]]
    planted_kept: bool
    """The done task's record was not touched by the exit."""
    in_flight: int
    """Registry units in flight once the task that left the block was done."""


async def exit_beside_a_done_tasks_record_of_the_same_frame(env: ExecEnv) -> BesideADoneTask:
    """White box of ``_entered_elsewhere``'s ``not task.done()`` filter. In a task, the shared
    instance ``S`` (entered twice: one block left, then ``await begin()``, a helper running
    ``S.__aenter__()``) is left by ``await S.__aexit__(None, None, None)`` from a frame that did
    not enter it, so the exit falls back to the task's last record. Before that exit a record is
    planted under a done task that is still referenced (its done callback never ran - the window
    between a task's end and its callbacks), its caller being the exiting frame: a done task's
    records are not "entered elsewhere", so the exit must still leave the task's own block."""
    shared = async_atomic()
    ended: list[asyncio.Task[None]] = [asyncio.create_task(yield_once())]
    await ended[0]
    seen: dict[str, Any] = {}

    async def begin() -> None:
        await shared.__aenter__()

    async def run() -> None:
        async with shared:
            pass
        await begin()
        await current_executor(ALIAS).execute("INSERT inner", None)
        frame = sys._getframe()
        task = asyncio.current_task()
        assert task is not None
        own = shared._records[task]
        planted = replace(own[-1], caller=(id(frame), frame.f_code))
        shared._records[ended[0]] = [planted]
        del frame, own, task
        await shared.__aexit__(None, None, None)
        seen["planted_kept"] = shared._records.get(ended[0]) == [planted]

    error = await raised_by(asyncio.create_task(run()))
    planted_kept = seen.get("planted_kept", False)
    ended.clear()
    await settle(in_flight_is(0))
    return BesideADoneTask(error, logged(env), planted_kept, registry.in_flight(ALIAS))


# -- the exit matches the frame that entered (Decision 5) ------------------------------------
async def shared_instance_nested_in_one_frame(env: ExecEnv) -> list[tuple[str, str | None]]:
    """``async with S: write; async with S: write; write`` - both blocks entered by one frame;
    what the driver logged."""
    shared = async_atomic()
    async with shared:
        await current_executor(ALIAS).execute("INSERT outer", None)
        async with shared:
            await current_executor(ALIAS).execute("INSERT inner", None)
        await current_executor(ALIAS).execute("INSERT after", None)
    return logged(env)


async def shared_instance_entered_through_an_exit_stack(
    env: ExecEnv,
) -> tuple[BaseException | None, list[tuple[str, str | None]]]:
    """``AsyncExitStack.enter_async_context(S)`` twice, a write in each: the blocks are entered from
    ``enter_async_context`` and left from ``AsyncExitStack.__aexit__`` (no exit frame matches an
    entry frame); what the stack raised and what the driver logged."""
    shared = async_atomic()

    async def run() -> None:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(shared)
            await current_executor(ALIAS).execute("INSERT outer", None)
            await stack.enter_async_context(shared)
            await current_executor(ALIAS).execute("INSERT inner", None)

    error = await raised_by(run())
    return error, logged(env)


# -- a shared generator closed inside another task's block (Decision 5) -----------------------
@dataclass(frozen=True)
class ClosedInsideAnotherBlock:
    close_error: BaseException | None
    """What ``aclose()`` of the owner's generator raised in the closing task, inside its block."""
    statement_error: BaseException | None
    """What the closing task's statement after the refused close raised."""
    same_executor: bool
    """That statement ran on the executor the closing task's block pinned (not on a borrow)."""
    block_error: BaseException | None
    """What the closing task's block raised (its exit included)."""
    logged: list[tuple[str, str | None]]
    """Logged once the closing task's block was left, the owner still alive."""
    borrows: int
    in_flight_while_owner_alive: int
    settled: bool
    """The owner's pin was returned once the owner was done and dropped."""
    logged_after: list[tuple[str, str | None]]
    released: list[bool]


async def shared_generator_closed_inside_another_tasks_block(
    env: ExecEnv,
) -> ClosedInsideAnotherBlock:
    """Task A takes one row of a generator that holds the shared instance ``S`` (A's outermost
    block) and stays alive; task B, inside its own ``async with S:``, writes, ``aclose()``s A's
    generator, writes again and leaves its block. Then A ends and is dropped."""
    shared = async_atomic()
    handed, finish = asyncio.Event(), asyncio.Event()
    kept: list[AsyncGenerator[int]] = []
    seen: dict[str, Any] = {}

    async def held() -> AsyncGenerator[int]:
        async with shared:
            await current_executor(ALIAS).execute("INSERT gen", None)
            yield 1
            yield 2

    async def owner() -> None:
        rows = held()
        await rows.__anext__()
        kept.append(rows)
        handed.set()
        await finish.wait()

    async def closer() -> None:
        async with shared:
            await current_executor(ALIAS).execute("INSERT b1", None)
            pinned = current_executor(ALIAS)
            seen["close"] = await raised_by(kept.pop().aclose())
            seen["statement"] = await raised_by(current_executor(ALIAS).execute("INSERT b2", None))
            seen["same"] = isinstance(pinned, PinnedExecutor) and current_executor(ALIAS) is pinned

    running = asyncio.create_task(owner())
    await handed.wait()
    block_error = await raised_by(asyncio.create_task(closer()))
    then, borrows, in_flight = logged(env), env.default.borrows, registry.in_flight(ALIAS)
    finish.set()
    await running
    del running
    settled = await settle(in_flight_is(0))
    return ClosedInsideAnotherBlock(
        seen.get("close"),
        seen.get("statement"),
        seen.get("same", False),
        block_error,
        then,
        borrows,
        in_flight,
        settled,
        logged(env),
        env.default.released,
    )


# -- an inner block entered by a helper, left directly (Decision 5) ---------------------------
async def shared_instance_entered_by_a_helper_left_directly(
    env: ExecEnv,
) -> tuple[BaseException | None, list[tuple[str, str | None]], int]:
    """``async with S: write; await begin(); write; await S.__aexit__(None, None, None); write``
    where ``begin()`` is a coroutine that runs ``await S.__aenter__()``: the inner block's entry
    frame (the helper) is gone when ``f`` leaves it; what ``f`` raised, what the driver logged and
    the registry units in flight afterwards."""
    shared = async_atomic()

    async def begin() -> None:
        await shared.__aenter__()

    async def run() -> None:
        async with shared:
            await current_executor(ALIAS).execute("INSERT outer", None)
            await begin()
            await current_executor(ALIAS).execute("INSERT inner", None)
            await shared.__aexit__(None, None, None)
            await current_executor(ALIAS).execute("INSERT after", None)

    error = await raised_by(run())
    return error, logged(env), registry.in_flight(ALIAS)


# -- a block left without a frame match around a suspended generator (Decision 5) ------------
@dataclass(frozen=True)
class UnmatchedExit:
    error: BaseException | None
    """What leaving the outer block raised."""
    logged: list[tuple[str, str | None]]
    close_error: BaseException | None
    """What closing the generator afterwards (in the same task) raised."""
    logged_after_close: list[tuple[str, str | None]]
    in_flight: int


async def shared_block_left_unmatched_around_a_broken_async_for(
    env: ExecEnv, how: str, generator_entry: str = "direct"
) -> UnmatchedExit:
    """A shared instance ``S`` (entered once before) is entered through ``how`` -
    ``"exit_stack"`` (``AsyncExitStack.enter_async_context``) or ``"helper"`` (a coroutine running
    ``S.__aenter__()``, left by another one running ``S.__aexit__``) - so no exit frame matches its
    record; inside, a write and ``async for ... break`` over a generator that enters ``S`` too.
    Then the generator is closed in the same task. ``generator_entry``: the generator enters ``S``
    with ``async with`` (``"direct"``) or through an ``AsyncExitStack`` (``"exit_stack"``)."""
    shared = async_atomic()
    async with shared:
        pass
    rows = _rows(shared) if generator_entry == "direct" else _rows_through_an_exit_stack(shared)

    async def begin() -> None:
        await shared.__aenter__()

    async def end() -> None:
        await shared.__aexit__(None, None, None)

    async def body() -> None:
        await current_executor(ALIAS).execute("INSERT w1", None)
        async for _row in rows:
            break

    async def run() -> None:
        if how == "exit_stack":
            async with AsyncExitStack() as stack:
                await stack.enter_async_context(shared)
                await body()
        else:
            await begin()
            await body()
            await end()

    error = await raised_by(run())
    before = logged(env)
    close_error = await raised_by(rows.aclose())
    return UnmatchedExit(error, before, close_error, logged(env), registry.in_flight(ALIAS))


async def generator_with_an_exit_stack_consumed_inside_a_shared_block(
    env: ExecEnv,
) -> tuple[BaseException | None, list[tuple[str, str | None]], int]:
    """``async with S:`` around ``async for`` over a generator that enters ``S`` through an
    ``AsyncExitStack`` and is consumed to the end (its exit runs while it is running): a plain
    nested block - savepoint released, the outer block commits."""
    shared = async_atomic()

    async def run() -> None:
        async with shared:
            await current_executor(ALIAS).execute("INSERT outer", None)
            async for _row in _rows_through_an_exit_stack(shared):
                await current_executor(ALIAS).execute("INSERT row", None)

    error = await raised_by(run())
    return error, logged(env), registry.in_flight(ALIAS)


def records_of(block: AsyncAtomic) -> int:
    """How many open records ``block`` holds, over all tasks."""
    return sum(len(records) for records in block._records.values())


__all__ = [
    "SETTLE_ROUNDS",
    "BesideADoneTask",
    "ClosedInsideAnotherBlock",
    "Collected",
    "DoneOwner",
    "NestedOutOfOrder",
    "OutOfOrder",
    "OuterLeftOpen",
    "SharedAroundItsGenerator",
    "SharedFinalized",
    "SharedRefused",
    "UnmatchedExit",
    "exit_beside_a_done_tasks_record_of_the_same_frame",
    "exit_without_a_record",
    "generator_finalized_after_its_task_was_collected",
    "generator_with_an_exit_stack_consumed_inside_a_shared_block",
    "in_flight_is",
    "nested_block_exited_before_its_inner_one",
    "notes_of",
    "once_entered_instance_exited_after_its_owner_ended",
    "outer_block_around_a_broken_async_for",
    "outer_block_left_while_the_generator_is_still_open",
    "records_of",
    "settle",
    "shared_block_abandoned_with_a_rollback_exc",
    "shared_block_left_unmatched_around_a_broken_async_for",
    "shared_generator_closed_inside_another_tasks_block",
    "shared_generator_finalized_during_another_block",
    "shared_instance_around_its_own_generator",
    "shared_instance_entered_by_a_helper_left_directly",
    "shared_instance_entered_through_an_exit_stack",
    "shared_instance_exited_from_another_task_with_one_record",
    "shared_instance_nested_in_one_frame",
    "shared_record_of_a_done_owner",
]

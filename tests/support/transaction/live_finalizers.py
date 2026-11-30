"""Blocks exited in another task and blocks open during ``close()`` (ADR-0011 Decisions 5 and 9,
ADR-0001 Decision 10a).

An async generator that holds an ``async_atomic`` block of an instance entered once and is
finalized (``aclose()`` / ``athrow()``) in another task exits the block there: the exit requests
are refused by the owner rule (``ConcurrentQueryError``, a note on the block's exception), nothing
is committed, the pin is released and the driver's reset ends the transaction (ADR-0003 Decision 7
amendment). A *shared* instance (entered more than once) refuses such an exit with
``RuntimeError`` and touches no record; its pin is returned once the owner task is collected
(Decision 5, amended 2026-11-30). An outer block left while a generator's inner block is still
open (``async for ... break``) rolls back and raises ``RuntimeError`` (Decision 6, amended
2026-11-30); while a generator holding the outermost block is suspended, the task iterating it
cannot use that connection (ADR-0001 Decision 3 amendment). Most scenarios run on a pool of one connection (the ``single_pool`` fixture), so "the
next borrower" is the connection the block held.

Every function only *observes* and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import gc
import weakref
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import ExitStack, asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
from functools import partial
from typing import Any
from unittest import mock

from tests.support.aio import wait_until
from tests.support.executors.ops import in_child_task, raised_by, yield_once
from tests.support.hooks.events import Recorder
from tests.support.hooks.scenarios import registered
from tests.support.transaction.live_sql import (
    PoolSnapshot,
    ScenarioError,
    baseline_snapshot,
    committed_names,
    first_of,
    in_transaction,
    insert,
    observed_controls,
    settled_snapshot,
    visible_names,
)


async def _awaited(awaitable: Awaitable[Any]) -> Any:
    return await awaitable


async def in_other_task(awaitable: Awaitable[Any]) -> BaseException | None:
    """Await ``awaitable`` (``anext`` / ``aclose`` / ``athrow`` of a generator) in a child task;
    the error it raises, or ``None``."""
    return await raised_by(in_child_task(_awaited(awaitable)))


# --------------------------------------------------------------------------- refused requests
_ENDING_CONTROLS = ("commit", "rollback", "release_savepoint", "rollback_to_savepoint")


def _spy(name: str, original: Callable[..., Any], attempts: list[tuple[str, str | None]]) -> Any:
    async def call(self: Any, *args: Any) -> None:
        try:
            await original(self, *args)
        except BaseException as exc:
            attempts.append((name, type(exc).__name__))
            raise
        attempts.append((name, None))

    return call


@contextmanager
def control_attempts() -> Generator[list[tuple[str, str | None]]]:
    """Every COMMIT / ROLLBACK / RELEASE SAVEPOINT / ROLLBACK TO SAVEPOINT asked of a
    ``PinnedExecutor``, as ``(method, name of the error it raised or None)``. A request the owner
    rule refuses never reaches an observer (the check comes before the event), so it is seen here."""
    from asyncopation.connection.executor import PinnedExecutor

    attempts: list[tuple[str, str | None]] = []
    with ExitStack() as stack:
        for name in _ENDING_CONTROLS:
            original = getattr(PinnedExecutor, name)
            stack.enter_context(
                mock.patch.object(PinnedExecutor, name, _spy(name, original, attempts))
            )
        yield attempts


@dataclass(frozen=True)
class Finalized:
    error: BaseException | None
    """What ``aclose()`` / ``athrow()`` raised in the finalizing task."""
    thrown: BaseException | None
    """The exception thrown in (``athrow``), to compare by identity."""
    ran: list[str]
    controls: list[str]
    rows: list[str]
    next_in_transaction: bool | None
    next_sees: list[str] | None
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot


async def _next_borrower(table: str) -> tuple[bool | None, list[str] | None]:
    """What the next borrower of the (single) pooled connection sees, or ``(None, None)`` when it
    cannot borrow."""
    try:
        return await in_transaction(), await visible_names(table)
    except Exception:
        return None, None


async def generator_finalized_in_another_task(table: str, *, how: str) -> Finalized:
    """``async with async_atomic(): insert; on_commit; yield`` advanced in this task, then
    finalized in a child task by ``aclose()`` (``how="aclose"``) or ``athrow(ScenarioError)``
    (``how="athrow"``)."""
    from asyncopation import async_atomic, on_commit

    baseline = await baseline_snapshot()
    ran: list[str] = []
    recorder = Recorder()
    thrown = ScenarioError("thrown into the generator")

    async def holder() -> AsyncGenerator[None]:
        async with async_atomic():
            await insert("a", table)
            await on_commit(partial(ran.append, "hook"))
            yield
            await insert("b", table)

    with registered(recorder):  # global: the finalizing task is observed too
        agen = holder()
        await anext(agen)
        finalize = agen.aclose() if how == "aclose" else agen.athrow(thrown)
        error = await in_other_task(finalize)
    next_in_transaction, next_sees = await _next_borrower(table)
    return Finalized(
        error,
        thrown,
        ran,
        observed_controls(recorder),
        await committed_names(table),
        next_in_transaction,
        next_sees,
        baseline,
        await settled_snapshot(baseline),
    )


async def generator_exhausted_in_another_task(table: str) -> Finalized:
    """The generator's block exits *normally* in another task: its COMMIT is refused with
    ``ConcurrentQueryError``; no transaction may stay open on the pooled connection."""
    from asyncopation import async_atomic, on_commit

    baseline = await baseline_snapshot()
    ran: list[str] = []
    recorder = Recorder()

    async def holder() -> AsyncGenerator[None]:
        async with async_atomic():
            await insert("a", table)
            await on_commit(partial(ran.append, "hook"))
            yield

    with registered(recorder):
        agen = holder()
        await anext(agen)
        error = await in_other_task(anext(agen))
    next_in_transaction, next_sees = await _next_borrower(table)
    return Finalized(
        error,
        None,
        ran,
        observed_controls(recorder),
        await committed_names(table),
        next_in_transaction,
        next_sees,
        baseline,
        await settled_snapshot(baseline),
    )


@dataclass(frozen=True)
class NestedFinalized:
    outer_error: BaseException | None
    controls: list[str]
    rows: list[str]
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot


async def nested_generator_finalized_in_another_task(table: str) -> NestedFinalized:
    """The outer block runs in this task; a generator holding a *nested* block (an instance entered
    once) is finalized in a child task. Its savepoint is neither rolled back nor released, so the
    outer block is marked and must not COMMIT (Decision 9): it rolls back and raises the D3 error."""
    from asyncopation import async_atomic

    baseline = await baseline_snapshot()
    recorder = Recorder()

    async def holder() -> AsyncGenerator[None]:
        async with async_atomic():
            await insert("b", table)
            yield

    async def outer() -> None:
        async with async_atomic():
            await insert("a", table)
            agen = holder()
            await anext(agen)
            await in_other_task(agen.aclose())

    with registered(recorder):
        outer_error = await raised_by(outer())
    return NestedFinalized(
        outer_error,
        observed_controls(recorder),
        await committed_names(table),
        baseline,
        await settled_snapshot(baseline),
    )


# --------------------------------------------------------------------------- owner task done
async def _never() -> None:
    await asyncio.Event().wait()


async def _holder(block: Any, name: str, table: str, *, mark: bool = False) -> AsyncGenerator[None]:
    """Enters ``block``, writes ``name`` and yields; ``mark``: the transaction is marked first by a
    ``TimeoutError`` that holds the owner task through ``rollback_exc`` (inside the generator: while
    it is suspended, its task cannot use the block's connection - ADR-0001 Decision 3 amendment)."""
    async with block:
        await insert(name, table)
        if mark:
            await _mark_through_timeout()
        yield


async def _double_holder(block: Any, table: str, *, mark: bool) -> AsyncGenerator[None]:
    """Enters ``block`` twice (two open records of one task) and yields inside both; ``mark``: a
    ``TimeoutError`` of ``asyncio.timeout`` marks the transaction first (``_mark_through_timeout``),
    so ``rollback_exc`` holds the owner task."""
    async with block:
        await insert("a", table)
        async with block:
            await insert("b", table)
            if mark:
                await _mark_through_timeout()
            yield


async def _mark_through_timeout() -> None:
    """A ``savepoint=False`` block left by ``asyncio.timeout``'s ``TimeoutError``: the transaction is
    marked and ``rollback_exc`` is that error, whose traceback holds the ``Timeout`` and so the
    current task."""
    from asyncopation import async_atomic

    with suppress(TimeoutError):
        async with async_atomic(savepoint=False):
            async with asyncio.timeout(0):
                await _never()


async def _collect_and_settle(
    owner_ref: weakref.ref[asyncio.Task[Any]], baseline: PoolSnapshot
) -> tuple[bool, PoolSnapshot]:
    """Collect garbage, let the loop's async-generator finalizers return the pin, then collect
    again: whether the owner task is gone, and the settled pool. (The pin's finalizer resurrects
    what it reaches - the owner included, through ``rollback_exc`` - until it has run.)"""
    gc.collect()
    await yield_once()
    pool = await settled_snapshot(baseline)
    gc.collect()
    return owner_ref() is None, pool


@dataclass(frozen=True)
class SharedRefusal:
    error: BaseException | None
    """What finalizing a generator holding the shared instance in another task raised."""
    owner_error: BaseException | None
    """What the owner task raised while it opened its blocks (``None``: the premise holds)."""
    in_flight_while_owner_alive: int
    """Registry units in flight right after the refusal, before the owner task is collected."""
    other_error: BaseException | None
    """What the block another task ran on the same instance raised (``None``: it committed)."""
    owner_collected: bool
    pool_before: PoolSnapshot
    pool_after_collection: PoolSnapshot
    rows: list[str]


SHARED_CASES = ["two-open-records", "one-open-record", "rollback-exc-holds-owner", "other-task"]
"""How the shared instance (entered twice) is held when a generator holding it is finalized in
another task: two open records of one done owner task; one open record (the first entry already
left); two records with the transaction marked by a ``TimeoutError`` that holds the owner through
``rollback_exc``; one record of a live owner while another task runs a block on the instance."""


async def shared_instance_finalized_elsewhere(table: str, *, case: str) -> SharedRefusal:
    """A shared instance (entered more than once) refuses an exit from a task that has no record
    with ``RuntimeError`` naming ``contextlib.aclosing`` and touches no record (Decision 5, amended
    2026-11-30). The owner's pin is returned once the owner task is collected."""
    from asyncopation import async_atomic
    from asyncopation.connection import registry

    baseline = await baseline_snapshot()
    block = async_atomic()
    keep: list[Any] = []
    owner_entered, owner_release = asyncio.Event(), asyncio.Event()
    other_entered, other_release = asyncio.Event(), asyncio.Event()

    async def owner_body() -> None:
        if case == "one-open-record":
            async with block:
                pass
        if case in ("two-open-records", "rollback-exc-holds-owner"):
            # One generator holds both records: while a generator holding the outermost block is
            # suspended, its task cannot open another block (ADR-0001 Decision 3 amendment).
            keep.append(_double_holder(block, table, mark=case == "rollback-exc-holds-owner"))
        else:
            keep.append(_holder(block, "a", table))
        await anext(keep[-1])
        owner_entered.set()
        if case == "other-task":
            await owner_release.wait()

    async def other_body() -> None:
        async with block:
            await insert("c", table)
            other_entered.set()
            await other_release.wait()

    owner = asyncio.create_task(owner_body())
    other: asyncio.Task[None] | None = None
    if case == "other-task":
        await first_of(owner_entered, owner)  # the owner entered first
        other = asyncio.create_task(other_body())
        await first_of(other_entered, other)
    else:
        await raised_by(owner)
    error = await in_other_task(keep[-1].aclose()) if keep else None
    in_flight = registry.in_flight("default")
    other_error = None
    if other is not None:
        other_release.set()
        other_error = await raised_by(other)
    owner_release.set()
    owner_error = await raised_by(owner)
    owner_ref = weakref.ref(owner)
    keep.clear()
    del owner
    collected, pool = await _collect_and_settle(owner_ref, baseline)
    return SharedRefusal(
        error,
        owner_error,
        in_flight,
        other_error,
        collected,
        baseline,
        pool,
        await committed_names(table),
    )


@dataclass(frozen=True)
class OnceFinalized:
    error: BaseException | None
    """What ``athrow()`` raised in the finalizing task."""
    thrown: BaseException
    owner_error: BaseException | None
    """What the owner task raised while it opened the block (``None``: the premise holds)."""
    owner_done: bool
    controls: list[str]
    attempts: list[tuple[str, str | None]]
    """The ending requests asked of the executor (``control_attempts``), refused ones included."""
    rows: list[str]
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot


async def entered_once_owner_done(table: str, *, via_rollback_exc: bool) -> OnceFinalized:
    """An instance entered once, its owner task done but still referenced - by this function and,
    with ``via_rollback_exc``, also through ``rollback_exc`` (a ``TimeoutError`` of
    ``asyncio.timeout``): the generator holding it is finalized (``athrow``) in another task and
    exits the block there with the only record there was - a ROLLBACK attempt (refused by the
    owner rule, a note), the original exception kept, the pin returned (Decision 5)."""
    from asyncopation import async_atomic

    baseline = await baseline_snapshot()
    recorder = Recorder()
    block = async_atomic()
    keep: list[Any] = []
    thrown = ScenarioError("thrown into the generator")

    async def owner_body() -> None:
        keep.append(_holder(block, "a", table, mark=via_rollback_exc))
        await anext(keep[-1])

    with registered(recorder), control_attempts() as attempts:
        owner = asyncio.create_task(owner_body())
        owner_error = await raised_by(owner)
        error = await in_other_task(keep[-1].athrow(thrown))
    return OnceFinalized(
        error,
        thrown,
        owner_error,
        owner.done(),
        observed_controls(recorder),
        attempts,
        await committed_names(table),
        baseline,
        await settled_snapshot(baseline),
    )


# --------------------------------------------------------------------------- nesting order
@dataclass(frozen=True)
class BrokenOff:
    error: BaseException | None
    """What the outer block raised."""
    ran: list[str]
    controls: list[str]
    rows: list[str]
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot


async def outer_block_around_a_broken_off_generator(table: str) -> BrokenOff:
    """``async with async_atomic(): insert; on_commit; async for _ in gen(): break`` where ``gen``
    holds a nested block: the outer block is left while the generator's block is still open, so
    it rolls back and raises ``RuntimeError`` naming ``contextlib.aclosing`` (Decision 6, amended
    2026-11-30). The generator is finalized by the loop afterwards."""
    from asyncopation import async_atomic, on_commit

    baseline = await baseline_snapshot()
    recorder = Recorder()
    ran: list[str] = []

    async def names() -> AsyncGenerator[str]:
        async with async_atomic():
            await insert("b", table)
            yield "b"
            yield "c"

    async def run() -> None:
        async with async_atomic():
            await insert("a", table)
            await on_commit(partial(ran.append, "hook"))
            async for _name in names():
                break

    with registered(recorder):
        error = await raised_by(run())
        gc.collect()
        await yield_once()  # the generator's finalizer runs
    return BrokenOff(
        error,
        ran,
        observed_controls(recorder),
        await committed_names(table),
        baseline,
        await settled_snapshot(baseline),
    )


@dataclass(frozen=True)
class OuterLeftOpen:
    middle_error: BaseException | None
    """What the middle block raised (caught inside the outer block)."""
    outer_error: BaseException | None
    controls: list[str]
    rows: list[str]
    pool_before: PoolSnapshot
    pool_while_suspended: PoolSnapshot
    """The settled pool after the outer block, the generator still suspended."""
    close_error: BaseException | None
    """What closing the generator afterwards (in this task) raised."""
    controls_after_close: list[str]


async def outer_block_left_while_a_generator_block_is_open(table: str) -> OuterLeftOpen:
    """outer { insert; middle { insert; take one row of a generator holding a block } } - the
    middle block exits while the generator's block is still open (its ``RuntimeError`` is caught);
    the outer block then exits normally with the generator still suspended, and the generator is
    closed afterwards (Decision 6, amended 2026-11-30)."""
    from asyncopation import async_atomic

    baseline = await baseline_snapshot()
    recorder = Recorder()
    seen: list[BaseException | None] = []

    async def names() -> AsyncGenerator[str]:
        async with async_atomic():
            await insert("c", table)
            yield "c"
            yield "d"

    rows = names()

    async def middle() -> None:
        async with async_atomic():
            await insert("b", table)
            await anext(rows)

    async def outer() -> None:
        async with async_atomic():
            await insert("a", table)
            seen.append(await raised_by(middle()))

    with registered(recorder):
        outer_error = await raised_by(outer())
        controls = observed_controls(recorder)
        pool_while_suspended = await settled_snapshot(baseline)
        close_error = await raised_by(rows.aclose())
        controls_after_close = observed_controls(recorder)
    return OuterLeftOpen(
        seen[0] if seen else None,
        outer_error,
        controls,
        await committed_names(table),
        baseline,
        pool_while_suspended,
        close_error,
        controls_after_close,
    )


# --------------------------------------------------------------------------- generator-held pin
@dataclass(frozen=True)
class WriteAfterBreak:
    error: BaseException | None
    """What the use beside the suspended generator raised."""
    ran: list[str]
    """The ``on_commit`` callbacks that ran."""
    rows: list[str]
    """The committed names once the generator was closed."""
    close_error: BaseException | None
    """What closing the generator (in this task) raised."""
    pool_before: PoolSnapshot
    pool_after_close: PoolSnapshot


async def _beside_holder(what: str, table: str, ran: list[str]) -> None:
    """One use of the database by the task iterating a suspended holder: ``"write"`` - a raw
    insert, ``"block"`` - a new ``async_atomic`` block that inserts, ``"on_commit"``."""
    from asyncopation import async_atomic, on_commit

    if what == "write":
        await insert("outside", table)
    elif what == "block":
        async with async_atomic():
            await insert("outside", table)
    else:
        await on_commit(partial(ran.append, "hook"))


async def write_beside_a_suspended_holder(
    table: str, *, where: str, what: str = "write"
) -> WriteAfterBreak:
    """``async for _ in gen(): ...; break`` where ``gen`` holds the outermost block (it wrote "a"); a
    use of the database in the iterating task (``what``: ``"write"``, ``"block"``, ``"on_commit"``)
    - ``where="inside"`` the loop body, ``"after"`` the break - is refused while the generator is
    suspended (ADR-0001 Decision 3 amendment; inside the body this diverges from sync Django). The
    generator is then closed in this task."""
    from asyncopation import async_atomic

    baseline = await baseline_snapshot()
    seen: list[BaseException | None] = []
    ran: list[str] = []

    async def names() -> AsyncGenerator[str]:
        async with async_atomic():
            await insert("a", table)
            yield "a"
            yield "b"

    rows = names()
    async for _name in rows:
        if where == "inside":
            seen.append(await raised_by(_beside_holder(what, table, ran)))
        break
    if where == "after":
        seen.append(await raised_by(_beside_holder(what, table, ran)))
    close_error = await raised_by(rows.aclose())
    return WriteAfterBreak(
        seen[0] if seen else None,
        ran,
        await committed_names(table),
        close_error,
        baseline,
        await settled_snapshot(baseline),
    )


@dataclass(frozen=True)
class ContextManagerBlock:
    error: BaseException | None
    seen_inside: list[str] | None
    """The names the body of the ``async with`` saw (its own uncommitted write included)."""
    controls: list[str]
    rows: list[str]
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot


async def block_in_an_async_context_manager(table: str) -> ContextManagerBlock:
    """``async with tx(): insert; read`` where ``tx`` is a ``contextlib.asynccontextmanager``
    generator that opens the block and yields inside it: the generator is suspended while the body
    runs, but ``async with`` drives it, so the pin serves the body (ADR-0001 Decision 3
    amendment)."""
    from asyncopation import async_atomic

    baseline = await baseline_snapshot()
    recorder = Recorder()
    seen: list[list[str]] = []

    @asynccontextmanager
    async def tx() -> AsyncGenerator[None]:
        async with async_atomic():
            yield

    async def run() -> None:
        async with tx():
            await insert("a", table)
            seen.append(await visible_names(table))

    with registered(recorder):
        error = await raised_by(run())
    return ContextManagerBlock(
        error,
        seen[0] if seen else None,
        observed_controls(recorder),
        await committed_names(table),
        baseline,
        await settled_snapshot(baseline),
    )


@dataclass(frozen=True)
class AfterHolderClosed:
    close_error: BaseException | None
    error: BaseException | None
    """What the statement after closing the generator raised."""
    in_transaction: bool | None
    """Whether that statement's session was inside a transaction (``None``: it failed)."""
    rows: list[str]
    """What another session sees: the generator's write rolled back, the statement's committed."""
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot


async def statement_after_the_holder_was_closed(table: str) -> AfterHolderClosed:
    """``async for _ in gen(): break`` where ``gen`` holds the outermost block (it wrote "a"); the
    generator is closed in this task (its block rolls back), then the task writes "outside": the
    write borrows a connection again and is committed on its own (autocommit)."""
    from asyncopation import async_atomic

    baseline = await baseline_snapshot()
    seen: list[bool] = []

    async def names() -> AsyncGenerator[str]:
        async with async_atomic():
            await insert("a", table)
            yield "a"
            yield "b"

    async def write() -> None:
        await insert("outside", table)
        seen.append(await in_transaction())

    rows = names()
    async for _name in rows:
        break
    close_error = await raised_by(rows.aclose())
    error = await raised_by(write())
    return AfterHolderClosed(
        close_error,
        error,
        seen[0] if seen else None,
        await committed_names(table),
        baseline,
        await settled_snapshot(baseline),
    )


@dataclass(frozen=True)
class SharedAroundItsGenerator:
    error: BaseException | None
    """What the outer block raised."""
    controls: list[str]
    rows: list[str]
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot
    """The settled pool after the outer block, the generator still suspended."""
    close_error: BaseException | None
    """What closing the generator afterwards (in this task) raised."""
    controls_after_close: list[str]


async def shared_block_around_its_own_generator(table: str) -> SharedAroundItsGenerator:
    """``async with S: insert; async for _ in gen(): break`` where ``gen`` enters the same shared
    instance ``S`` in the same task, inserts and yields: the outer exit leaves its own record out of
    nesting order - it rolls back and raises ``RuntimeError`` (ADR-0011 Decisions 5 and 6, amended
    2026-11-30). The generator is closed in this task afterwards."""
    from asyncopation import async_atomic

    baseline = await baseline_snapshot()
    recorder = Recorder()
    shared = async_atomic()

    async def names() -> AsyncGenerator[str]:
        async with shared:
            await insert("b", table)
            yield "b"
            yield "c"

    rows = names()

    async def run() -> None:
        async with shared:
            await insert("a", table)
            async for _name in rows:
                break

    with registered(recorder):
        error = await raised_by(run())
        controls = observed_controls(recorder)
        pool_after = await settled_snapshot(baseline)
        close_error = await raised_by(rows.aclose())
        controls_after_close = observed_controls(recorder)
    return SharedAroundItsGenerator(
        error,
        controls,
        await committed_names(table),
        baseline,
        pool_after,
        close_error,
        controls_after_close,
    )


# --------------------------------------------------------------------------- close(timeout)
@dataclass(frozen=True)
class CloseWithOpenBlock:
    close_error: BaseException | None
    block_error: BaseException | None
    rows: list[str]
    in_flight: int
    closing_seen: bool | None
    """Whether ``close()`` was seen closing the loop's drivers while the block was still open
    (``None`` when ``close()`` gave up instead)."""


async def close_while_block_open(table: str, *, give_up_after: float | None) -> CloseWithOpenBlock:
    """``close(timeout)`` while a block is open in another task (ADR-0001 Decision 10a).
    ``give_up_after`` set: ``close()`` gives up, then the block runs its next statement (refused:
    the drivers were closed) and exits. ``None``: the block finishes while ``close()`` waits for it
    (it commits)."""
    from asyncopation import async_atomic, close
    from asyncopation.connection import registry

    entered, release = asyncio.Event(), asyncio.Event()

    async def block() -> None:
        async with async_atomic():
            await insert("a", table)
            entered.set()
            await release.wait()
            await insert("b", table)

    worker = asyncio.create_task(block())
    if not await first_of(entered, worker):  # the block failed before it was open
        return CloseWithOpenBlock(
            None,
            await raised_by(worker),
            await committed_names(table),
            registry.in_flight("default"),
            None,
        )
    closing_seen = None
    if give_up_after is not None:
        close_error = await raised_by(close(timeout=give_up_after))
        release.set()
        block_error = await raised_by(worker)
    else:
        closing = asyncio.create_task(close(timeout=10.0))

        async def is_closing() -> bool:
            return registry.is_closing(asyncio.get_running_loop())

        closing_seen = await raised_by(wait_until(is_closing, within=5.0)) is None
        release.set()
        block_error = await raised_by(worker)
        close_error = await raised_by(closing)
    return CloseWithOpenBlock(
        close_error,
        block_error,
        await committed_names(table),
        registry.in_flight("default"),
        closing_seen,
    )

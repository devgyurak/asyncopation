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
2026-11-30). Most scenarios run on a pool of one connection (the ``single_pool`` fixture), so "the
next borrower" is the connection the block held.

Every function only *observes* and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import gc
import weakref
from collections.abc import AsyncGenerator, Awaitable
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from typing import Any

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


async def _holder(block: Any, name: str, table: str) -> AsyncGenerator[None]:
    async with block:
        await insert(name, table)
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
        keep.append(_holder(block, "a", table))
        await anext(keep[-1])
        if case in ("two-open-records", "rollback-exc-holds-owner"):
            keep.append(_holder(block, "b", table))
            await anext(keep[-1])
        if case == "rollback-exc-holds-owner":
            await _mark_through_timeout()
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
    await raised_by(owner)
    owner_ref = weakref.ref(owner)
    keep.clear()
    del owner
    collected, pool = await _collect_and_settle(owner_ref, baseline)
    return SharedRefusal(
        error, in_flight, other_error, collected, baseline, pool, await committed_names(table)
    )


@dataclass(frozen=True)
class OnceFinalized:
    error: BaseException | None
    """What ``athrow()`` raised in the finalizing task."""
    thrown: BaseException
    owner_done: bool
    controls: list[str]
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
        keep.append(_holder(block, "a", table))
        await anext(keep[-1])
        if via_rollback_exc:
            await _mark_through_timeout()

    with registered(recorder):
        owner = asyncio.create_task(owner_body())
        await raised_by(owner)
        error = await in_other_task(keep[-1].athrow(thrown))
    return OnceFinalized(
        error,
        thrown,
        owner.done(),
        observed_controls(recorder),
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

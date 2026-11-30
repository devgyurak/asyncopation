"""Scenarios of the generator-held pin guard over the gated recording drivers of ``execenv``
(ADR-0001 Decision 3 amendment, ADR-0011 Decision 5): a pin opened inside an async generator (not
one driven by ``contextlib.asynccontextmanager``) serves the iterating task only while that
generator runs.

Each function only observes and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import gc
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
from functools import partial
from typing import Any

from asyncopation.connection import registry
from asyncopation.connection.executor import current_executor
from asyncopation.transaction import async_atomic, on_commit
from tests.support.aio import collect
from tests.support.executors.fakes import ExecEnv
from tests.support.transaction.unit_atomic import ALIAS, SELECT, kinds, logged
from tests.support.transaction.unit_script import raised_by

WRITE = "INSERT outside"


async def _rows() -> AsyncGenerator[int]:
    async with async_atomic():
        yield 1
        yield 2


async def _enter_a_block() -> None:
    async with async_atomic():
        pass


async def _read_a_stream() -> None:
    async with current_executor(ALIAS).stream(SELECT, None, 10) as chunks:
        await collect(chunks)


def _use(what: str, ran: list[str]) -> Callable[[], Coroutine[Any, Any, Any]]:
    return {
        "statement": lambda: current_executor(ALIAS).execute(WRITE, None),
        "stream": _read_a_stream,
        "block": _enter_a_block,
        "on_commit": lambda: on_commit(partial(ran.append, "hook")),
    }[what]


@dataclass(frozen=True)
class AfterBreak:
    error: BaseException | None
    """What the use after ``async for ... break`` raised."""
    ran: list[str]
    """The ``on_commit`` callbacks that ran."""
    kinds_before_close: list[str]
    kinds_after_close: list[str]
    in_flight: int
    """Registry units in flight once the generator was closed."""


async def use_after_a_broken_async_for(env: ExecEnv, what: str) -> AfterBreak:
    """``async for _ in rows(): break`` where ``rows()`` holds the outermost block, then ``what``
    (``"statement"`` on the current executor, ``"stream"``: a stream opened and read on it,
    ``"block"``: a new ``async_atomic``, ``"on_commit"``)
    in the iterating task; the generator is closed (in this task) afterwards."""
    ran: list[str] = []
    rows = _rows()
    async for _row in rows:
        break
    error = await raised_by(_use(what, ran)())
    before = kinds(env)
    await rows.aclose()
    return AfterBreak(error, ran, before, kinds(env), registry.in_flight(ALIAS))


@dataclass(frozen=True)
class InsideBody:
    error: BaseException | None
    """What the use inside the ``async for`` body raised."""
    ran: list[str]
    kinds: list[str]
    """Logged once the generator was closed (``aclosing``)."""
    in_flight: int


async def use_inside_the_async_for_body(env: ExecEnv, what: str) -> InsideBody:
    """``async with aclosing(rows()) as it: async for _ in it: <what>; break`` where ``rows()`` holds
    the outermost block: in the loop body the generator is suspended too (a divergence from sync
    Django, where the body may query inside the generator's transaction)."""
    ran: list[str] = []
    seen: list[BaseException | None] = []
    async with aclosing(_rows()) as rows:
        async for _row in rows:
            seen.append(await raised_by(_use(what, ran)()))
            break
    return InsideBody(seen[0], ran, kinds(env), registry.in_flight(ALIAS))


@dataclass(frozen=True)
class NestedGenerators:
    outer_use: BaseException | None
    """What ``what`` raised in the outer generator's body while the inner one was suspended."""
    error: BaseException | None
    """What iterating the outer generator raised (the inner generator's statement included)."""
    ran: list[str]
    kinds: list[str]
    in_flight: int


async def use_in_an_outer_generator_over_an_inner_holder(
    env: ExecEnv, what: str
) -> NestedGenerators:
    """An outer generator iterates an inner one that opened the outermost block and runs a statement
    before it yields; between the inner generator's rows the outer one runs ``what`` in its own
    body. The task iterates the outer generator to the end (``aclosing`` at both levels)."""
    ran: list[str] = []

    async def inner() -> AsyncGenerator[int]:
        async with async_atomic():
            await current_executor(ALIAS).execute("INSERT inner", None)
            yield 1

    async def outer() -> AsyncGenerator[BaseException | None]:
        async with aclosing(inner()) as rows:
            async for _row in rows:
                yield await raised_by(_use(what, ran)())

    seen: list[BaseException | None] = []

    async def run() -> None:
        async with aclosing(outer()) as uses:
            async for use in uses:
                seen.append(use)

    error = await raised_by(run())
    return NestedGenerators(
        seen[0] if seen else None, error, ran, kinds(env), registry.in_flight(ALIAS)
    )


@dataclass(frozen=True)
class HolderGone:
    refused: BaseException | None
    """What closing the generator in another task raised (a shared instance refuses the exit)."""
    use: BaseException | None
    """What the owner's statement on the still-open pin raised afterwards (after ``gc``)."""
    logged: list[str]
    settled: bool
    """The pin was returned once the owner task was gone."""


async def shared_holder_closed_in_another_task(env: ExecEnv) -> HolderGone:
    """The shared instance ``X`` is entered twice by the owner task: once and left, then by a
    generator it iterates, which opens the outermost block. The generator is ``aclose()``d in
    another task (refused: ``RuntimeError``, the pin stays open); the owner, still alive, then runs
    a statement after ``gc.collect()``."""
    from tests.support.transaction.unit_records import in_flight_is, settle

    shared = async_atomic()
    entered, proceed = asyncio.Event(), asyncio.Event()
    kept: list[Any] = []
    seen: dict[str, Any] = {}

    async def held() -> AsyncGenerator[int]:
        async with shared:
            yield 1
            yield 2

    async def owner() -> None:
        async with shared:
            pass
        rows = held()
        await rows.__anext__()
        kept.append(rows)
        entered.set()
        await proceed.wait()
        gc.collect()
        seen["use"] = await raised_by(current_executor(ALIAS).fetch_all(SELECT, None))

    running = asyncio.create_task(owner())
    await entered.wait()
    refused = await raised_by(asyncio.create_task(kept.pop().aclose()))
    proceed.set()
    await running
    del running
    settled = await settle(in_flight_is(0))
    return HolderGone(refused, seen["use"], kinds(env), settled)


@dataclass(frozen=True)
class EagerChild:
    error: BaseException | None
    """What iterating the generator raised."""
    child_error: BaseException | None
    """What the child task raised (awaited by the generator after its yield)."""
    logged: list[tuple[str, str | None]]
    in_flight: int


async def eager_task_created_inside_a_generator(env: ExecEnv) -> EagerChild:
    """With ``asyncio.eager_task_factory`` (restored afterwards), an async generator creates a task
    that opens its own ``async_atomic`` block: the task's first step runs synchronously inside the
    generator's frame, so the generator is below the task's root frame when the pin is opened.
    After a suspension the task writes; the generator awaits the task after its yield and is
    iterated to the end (``aclosing``)."""
    await current_executor(ALIAS).fetch_all(SELECT, None)  # the driver is open before the task
    loop = asyncio.get_running_loop()
    previous = loop.get_task_factory()
    seen: list[BaseException | None] = []

    async def work() -> None:
        async with async_atomic():
            await asyncio.sleep(0)  # resumed by the loop, not from the generator
            await current_executor(ALIAS).execute("INSERT eager", None)

    async def rows() -> AsyncGenerator[int]:
        child = asyncio.create_task(work())
        yield 1
        seen.append(await raised_by(child))

    async def run() -> None:
        async with aclosing(rows()) as iterated:
            async for _row in iterated:
                pass

    loop.set_task_factory(asyncio.eager_task_factory)
    try:
        error = await raised_by(run())
    finally:
        loop.set_task_factory(previous)
    child_error = seen[0] if seen else RuntimeError("the generator never awaited its child")
    return EagerChild(error, child_error, logged(env), registry.in_flight(ALIAS))


@asynccontextmanager
async def _transaction() -> AsyncGenerator[None]:
    async with async_atomic():
        yield


@dataclass(frozen=True)
class Unguarded:
    error: BaseException | None
    kinds: list[str]
    in_flight: int


async def block_opened_in_an_async_context_manager(env: ExecEnv) -> Unguarded:
    """``async with tx(): statement`` where ``tx`` is an ``asynccontextmanager`` opening the block."""

    async def run() -> None:
        async with _transaction():
            await current_executor(ALIAS).execute(WRITE, None)

    error = await raised_by(run())
    return Unguarded(error, kinds(env), registry.in_flight(ALIAS))


async def statements_inside_the_generator_between_yields(env: ExecEnv) -> Unguarded:
    """A generator holding the outermost block runs a statement before each yield; the task
    iterates it to the end (``aclosing``)."""

    async def rows() -> AsyncGenerator[int]:
        async with async_atomic():
            await current_executor(ALIAS).execute("INSERT 1", None)
            yield 1
            await current_executor(ALIAS).execute("INSERT 2", None)
            yield 2

    async def run() -> None:
        async with aclosing(rows()) as iterated:
            async for _row in iterated:
                pass

    error = await raised_by(run())
    return Unguarded(error, kinds(env), registry.in_flight(ALIAS))


async def async_context_manager_inside_an_iterated_generator(env: ExecEnv) -> Unguarded:
    """A generator opens the block through an ``asynccontextmanager`` and runs statements while
    it runs (before and after a yield); the task iterates it to the end (``aclosing``)."""

    async def rows() -> AsyncGenerator[int]:
        async with _transaction():
            await current_executor(ALIAS).execute("INSERT 1", None)
            yield 1
            await current_executor(ALIAS).execute("INSERT 2", None)

    async def run() -> None:
        async with aclosing(rows()) as iterated:
            async for _row in iterated:
                pass

    error = await raised_by(run())
    return Unguarded(error, kinds(env), registry.in_flight(ALIAS))


@dataclass(frozen=True)
class AfterClose:
    error: BaseException | None
    rows: Any
    kinds: list[str]
    borrows: int
    in_flight: int


async def statement_after_the_generator_was_closed(env: ExecEnv, how: str) -> AfterClose:
    """``async for ... break`` over a generator holding the outermost block, closed in this task
    (``how``: ``"aclosing"`` - the ``async for`` inside ``async with aclosing(...)`` - or
    ``"aclose"``), then a statement on the current executor."""

    async def iterate() -> None:
        if how == "aclosing":
            async with aclosing(_rows()) as iterated:
                async for _row in iterated:
                    break
        else:
            rows = _rows()
            async for _row in rows:
                break
            await rows.aclose()

    await iterate()
    found: list[Any] = []

    async def read() -> None:
        found.append(await current_executor(ALIAS).fetch_all(SELECT, None))

    error = await raised_by(read())
    return AfterClose(
        error,
        found[0] if found else None,
        kinds(env),
        env.default.borrows,
        registry.in_flight(ALIAS),
    )


async def loop_body_inside_an_enclosing_block(env: ExecEnv) -> Unguarded:
    """The documented way to use the alias in an ``async for`` body over a generator that opens a
    block: an enclosing ``async_atomic()`` around the loop (the generator's block becomes a
    savepoint of it; the pin was opened outside any generator), the generator closed with
    ``aclosing``; a write in the loop body for every row."""

    async def run() -> None:
        async with async_atomic(), aclosing(_rows()) as rows:
            async for _row in rows:
                await current_executor(ALIAS).execute(WRITE, None)

    error = await raised_by(run())
    return Unguarded(error, kinds(env), registry.in_flight(ALIAS))


__all__ = [
    "AfterBreak",
    "AfterClose",
    "EagerChild",
    "HolderGone",
    "InsideBody",
    "NestedGenerators",
    "Unguarded",
    "async_context_manager_inside_an_iterated_generator",
    "block_opened_in_an_async_context_manager",
    "eager_task_created_inside_a_generator",
    "loop_body_inside_an_enclosing_block",
    "shared_holder_closed_in_another_task",
    "statement_after_the_generator_was_closed",
    "statements_inside_the_generator_between_yields",
    "use_after_a_broken_async_for",
    "use_in_an_outer_generator_over_an_inner_holder",
    "use_inside_the_async_for_body",
]

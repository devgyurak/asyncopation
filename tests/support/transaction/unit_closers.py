"""Scenarios of an async generator holding an ``async_atomic`` block that is closed from another
block - in another task (a generator of that task, or a task holding a block on another instance)
or inside a later block of its own task - over the gated recording drivers of ``execenv``
(ADR-0011 Decisions 5 and 6, amended 2026-11-30).

Each function only observes and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any

from asyncopation.connection import registry
from asyncopation.connection.executor import PinnedExecutor, current_executor
from asyncopation.transaction import async_atomic
from tests.support.executors.fakes import ExecEnv
from tests.support.transaction.unit_atomic import ALIAS, logged
from tests.support.transaction.unit_records import in_flight_is, settle
from tests.support.transaction.unit_script import raised_by


async def _held(block: Any) -> AsyncGenerator[int]:
    """A generator holding ``block`` that wrote "INSERT gen" before its first row."""
    async with block:
        await current_executor(ALIAS).execute("INSERT gen", None)
        yield 1
        yield 2


async def _write_close_write(kept: list[AsyncGenerator[int]], seen: dict[str, Any]) -> None:
    """Inside the closing block: write "INSERT b1", ``aclose()`` the kept generator, write
    "INSERT b2"; what the close and the second write raised and whether that write ran on the
    block's pin go to ``seen``."""
    await current_executor(ALIAS).execute("INSERT b1", None)
    pinned = current_executor(ALIAS)
    seen["close"] = await raised_by(kept.pop().aclose())
    seen["statement"] = await raised_by(current_executor(ALIAS).execute("INSERT b2", None))
    seen["same"] = isinstance(pinned, PinnedExecutor) and current_executor(ALIAS) is pinned


@dataclass(frozen=True)
class ClosedFromABlock:
    close_error: BaseException | None
    """What ``aclose()`` of the owner's generator raised in the closing block."""
    statement_error: BaseException | None
    """What the closing block's write after the close raised."""
    same_executor: bool
    """That write ran on the executor the closing block pinned (not on a borrow)."""
    block_error: BaseException | None
    """What the closing task raised (its block's exit included)."""
    logged: list[tuple[str, str | None]]
    """Logged once the closing task was done, the owner still alive."""
    in_flight_while_owner_alive: int
    settled: bool
    """Every pin was returned once the owner was done and dropped."""
    logged_after: list[tuple[str, str | None]]


async def _close_from_a_block(
    env: ExecEnv, held_by: Any, closer_block: Any, *, closer_is_a_generator: bool
) -> ClosedFromABlock:
    """Task A takes one row of a generator holding ``held_by`` and stays alive; task B, inside its
    own ``async with closer_block:`` (run by a generator B iterates when
    ``closer_is_a_generator``), writes "INSERT b1", ``aclose()``s A's generator, writes
    "INSERT b2" and leaves the block. Then A ends and is dropped."""
    handed, finish = asyncio.Event(), asyncio.Event()
    kept: list[AsyncGenerator[int]] = []
    seen: dict[str, Any] = {}

    async def owner() -> None:
        rows = _held(held_by)
        await rows.__anext__()
        kept.append(rows)
        handed.set()
        await finish.wait()

    async def body() -> None:
        await _write_close_write(kept, seen)

    async def in_a_generator() -> AsyncGenerator[None]:
        async with closer_block:
            await body()
            yield

    async def closer() -> None:
        if closer_is_a_generator:
            async with aclosing(in_a_generator()) as rows:
                async for _row in rows:
                    pass
        else:
            async with closer_block:
                await body()

    running = asyncio.create_task(owner())
    await handed.wait()
    block_error = await raised_by(asyncio.create_task(closer()))
    then, in_flight = logged(env), registry.in_flight(ALIAS)
    finish.set()
    await running
    del running
    settled = await settle(in_flight_is(0))
    return ClosedFromABlock(
        seen.get("close"),
        seen.get("statement"),
        seen.get("same", False),
        block_error,
        then,
        in_flight,
        settled,
        logged(env),
    )


async def shared_generator_closed_by_a_generator_of_another_task(env: ExecEnv) -> ClosedFromABlock:
    """GENCLOSER: A's generator holds the shared instance ``S``; the generator B iterates opens its
    own block on ``S`` and closes A's generator inside it (refused: shared). The refusal must not
    end B's generator's own pin."""
    shared = async_atomic()
    return await _close_from_a_block(env, shared, shared, closer_is_a_generator=True)


async def fresh_generator_closed_inside_another_instances_block(env: ExecEnv) -> ClosedFromABlock:
    """A's generator holds a fresh instance ``Y`` (entered once); task B, inside its own block on
    another fresh instance ``X``, closes it: ``Y``'s only record is left from B (Decision 5)."""
    return await _close_from_a_block(
        env, async_atomic(), async_atomic(), closer_is_a_generator=False
    )


# -- a shared generator closed in a block after its owner task ended (DONEOWNER) -------------
@dataclass(frozen=True)
class ClosedAfterItsOwnerEnded:
    owner_settled: bool
    """The owner task's records were dropped and its pin returned before the closing block."""
    close_error: BaseException | None
    """What ``aclose()`` of the ended owner's generator raised in the closing block."""
    statement_error: BaseException | None
    """What the closing block's write after the close raised."""
    same_executor: bool
    """That write ran on the executor the closing block pinned (not on a borrow)."""
    block_error: BaseException | None
    """What the closing task raised (its block's exit included)."""
    logged: list[tuple[str, str | None]]
    in_flight: int


async def shared_generator_closed_in_a_block_after_its_owner_ended(
    env: ExecEnv,
) -> ClosedAfterItsOwnerEnded:
    """DONEOWNER: task A takes one row of a generator holding the shared instance ``S`` and ends
    (its record is dropped, its pin returned); task B, inside its own ``async with S:``, writes
    "INSERT b1", ``aclose()``s the generator and writes "INSERT b2". The generator holds no record
    any more: its exit must not fall back to B's block (it takes the foreign path: refused)."""
    shared = async_atomic()
    kept: list[AsyncGenerator[int]] = []
    seen: dict[str, Any] = {}

    async def owner() -> None:
        rows = _held(shared)
        await rows.__anext__()
        kept.append(rows)

    async def closer() -> None:
        async with shared:
            await _write_close_write(kept, seen)

    await asyncio.create_task(owner())
    owner_settled = await settle(in_flight_is(0))
    block_error = await raised_by(asyncio.create_task(closer()))
    return ClosedAfterItsOwnerEnded(
        owner_settled,
        seen.get("close"),
        seen.get("statement"),
        seen.get("same", False),
        block_error,
        logged(env),
        registry.in_flight(ALIAS),
    )


# -- a generator closed inside a later block of its own task (GENLATER) -----------------------
@dataclass(frozen=True)
class ClosedInALaterBlock:
    close_error: BaseException | None
    """What ``aclose()`` of the generator raised inside the second block."""
    close_notes: tuple[str, ...]
    """The notes of the ``GeneratorExit`` the generator's exit saw (none when it raised nothing)."""
    inner_statement: BaseException | None
    """What a write of the second block after the close raised."""
    inner_error: BaseException | None
    """What leaving the second block raised (caught inside the outer block)."""
    outer_statement: BaseException | None
    """What a write of the outer block after the second block raised."""
    error: BaseException | None
    """What the outer block raised."""
    logged_after_close: list[tuple[str, str | None]]
    logged: list[tuple[str, str | None]]
    in_flight: int


async def generator_closed_inside_a_later_block_of_its_task(env: ExecEnv) -> ClosedInALaterBlock:
    """``async with S: write; g = gen(); anext(g); async with S: write; g.aclose(); write`` then a
    write in the outer block, where ``gen`` holds ``S`` too: the generator's exit must leave the
    generator's own record, not the second block's."""
    shared = async_atomic()
    seen: dict[str, Any] = {}
    notes: list[str] = []

    async def gen() -> AsyncGenerator[int]:
        try:
            async with shared:
                await current_executor(ALIAS).execute("INSERT gen", None)
                yield 1
        except GeneratorExit as exit_:
            notes.extend(getattr(exit_, "__notes__", ()))
            raise

    async def inner(rows: AsyncGenerator[int]) -> None:
        async with shared:
            await current_executor(ALIAS).execute("INSERT inner", None)
            seen["close"] = await raised_by(rows.aclose())
            seen["logged"] = logged(env)
            seen["inner_statement"] = await raised_by(
                current_executor(ALIAS).execute("INSERT inner-2", None)
            )

    async def run() -> None:
        async with shared:
            await current_executor(ALIAS).execute("INSERT outer", None)
            rows = gen()
            await rows.__anext__()
            seen["inner_error"] = await raised_by(inner(rows))
            seen["outer_statement"] = await raised_by(
                current_executor(ALIAS).execute("INSERT outer-2", None)
            )

    error = await raised_by(run())
    return ClosedInALaterBlock(
        seen.get("close"),
        tuple(notes),
        seen.get("inner_statement"),
        seen.get("inner_error"),
        seen.get("outer_statement"),
        error,
        seen.get("logged", []),
        logged(env),
        registry.in_flight(ALIAS),
    )


# -- a refused close's error kept after the closing task ended (LEAK) -------------------------
@dataclass(frozen=True)
class KeptRefusal:
    error: BaseException | None
    """The refusal, still referenced when ``in_flight`` was read."""
    block_left: bool
    """The closing task's block was left normally (else it ended with the block open)."""
    settled: bool
    in_flight: int


async def refused_close_kept_after_the_closing_task_ended(env: ExecEnv, how: str) -> KeptRefusal:
    """Task A takes one row of a generator holding the shared ``S`` and ends; task B, with its own
    block on ``S`` open, closes the generator (refused: ``RuntimeError``) and keeps the error
    beyond its own end. ``how``: ``"exited"`` - B's block is then left normally - or
    ``"abandoned"`` - B ends with its block still open. Afterwards both tasks are dropped and
    garbage collected while the error is still referenced."""
    shared = async_atomic()
    handed, finish = asyncio.Event(), asyncio.Event()
    kept: list[AsyncGenerator[int]] = []
    refused: list[BaseException | None] = []
    left: list[bool] = []

    async def owner() -> None:
        rows = _held(shared)
        await rows.__anext__()
        kept.append(rows)
        handed.set()
        await finish.wait()

    async def closer() -> None:
        await shared.__aenter__()
        refused.append(await raised_by(kept.pop().aclose()))
        if how == "exited":
            await shared.__aexit__(None, None, None)
            left.append(True)

    running = asyncio.create_task(owner())
    await handed.wait()
    await asyncio.create_task(closer())
    finish.set()
    await running
    del running
    settled = await settle(in_flight_is(0))
    return KeptRefusal(refused[0], bool(left), settled, registry.in_flight(ALIAS))


__all__ = [
    "ClosedAfterItsOwnerEnded",
    "ClosedFromABlock",
    "ClosedInALaterBlock",
    "KeptRefusal",
    "fresh_generator_closed_inside_another_instances_block",
    "generator_closed_inside_a_later_block_of_its_task",
    "refused_close_kept_after_the_closing_task_ended",
    "shared_generator_closed_by_a_generator_of_another_task",
    "shared_generator_closed_in_a_block_after_its_owner_ended",
]

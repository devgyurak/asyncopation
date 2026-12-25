"""Scenarios of ``async_atomic`` entries that fail, exits interrupted after a block error, recovered
RELEASE failures and hooks of a second alias, over the gated recording drivers of ``execenv``
(ADR-0011 Decisions 3, 5, 7, 9 and 10).

Every function here only *observes* and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from django.db import DatabaseError

from asyncopation.connection import registry
from asyncopation.connection.executor import current_executor, pin
from asyncopation.transaction import async_atomic, on_commit
from tests.support.engine.runs import Interrupt
from tests.support.executors.fakes import ExecEnv
from tests.support.transaction.unit_atomic import (
    ALIAS,
    SELECT,
    enter_and_exit,
    fail_next_control,
    kinds,
    logged,
)
from tests.support.transaction.unit_hooks import hook_of
from tests.support.transaction.unit_script import raised_by


# -- a failed entry (``__aenter__``) ---------------------------------------------------------
@dataclass(frozen=True)
class FailedBegin:
    error: BaseException | None
    failure: BaseException
    slot_after: Any
    """``executor.transaction`` of the raw pin after the failed entry."""
    hooks: list[str]
    """What ran of the hook a following block registered."""
    in_flight: int
    released: list[bool]


async def begin_failing_inside_a_raw_pin(env: ExecEnv) -> FailedBegin:
    """Inside a raw ``pin()``, a block's BEGIN fails; a following block registers a hook."""
    failure = DatabaseError("begin failed")
    hooks: list[str] = []
    async with pin(ALIAS) as executor:
        fail_next_control(env, failure)
        error = await raised_by(enter_and_exit(async_atomic()))
        slot_after = executor.transaction
        async with async_atomic():
            await on_commit(hook_of("sync", hooks, "after"))
    return FailedBegin(
        error, failure, slot_after, hooks, registry.in_flight(ALIAS), env.default.released
    )


@dataclass(frozen=True)
class RefusedSecondBlock:
    error: BaseException | None
    failure: BaseException
    statement_error: BaseException | None
    """What the owner's next statement raised."""
    depth: int
    kept: bool
    """The first block's state is still in the slot, marked with ``failure``."""
    logged: list[tuple[str, str | None]]


async def second_block_after_an_exit_that_left_its_transaction_open(
    env: ExecEnv,
) -> RefusedSecondBlock:
    """Inside a raw ``pin()``, a block's COMMIT fails with an error that is not the database's, so
    the transaction stays open; the owner then enters and exits a second block."""
    failure = ValueError("not the database's")

    async def first() -> None:
        async with async_atomic():
            fail_next_control(env, failure)

    async with pin(ALIAS) as executor:
        await raised_by(first())
        state = executor.transaction
        error = await raised_by(enter_and_exit(async_atomic()))
        kept = (
            state is not None
            and executor.transaction is state
            and state.needs_rollback
            and state.rollback_exc is failure
        )
        statement_error = await raised_by(executor.fetch_all(SELECT, None))
        return RefusedSecondBlock(
            error, failure, statement_error, executor.depth, kept, logged(env)
        )


async def begin_failing(env: ExecEnv) -> FailedBegin:
    """An outermost block whose BEGIN fails."""
    failure = DatabaseError("begin failed")
    fail_next_control(env, failure)
    error = await raised_by(enter_and_exit(async_atomic()))
    return FailedBegin(error, failure, None, [], registry.in_flight(ALIAS), env.default.released)


@dataclass(frozen=True)
class FailedNestedEntry:
    error: BaseException | None
    failure: BaseException
    depth: int
    shape: tuple[int, int]
    """``(len(atomic_blocks), len(savepoint_ids))`` after the failed entry."""
    outer_error: BaseException | None
    logged: list[tuple[str, str | None]]


async def savepoint_failing_on_a_nested_entry(env: ExecEnv) -> FailedNestedEntry:
    """outer { nested block whose SAVEPOINT fails, caught } exits normally."""
    failure = DatabaseError("savepoint failed")
    seen: list[Any] = []

    async def outer() -> None:
        async with async_atomic():
            executor: Any = current_executor(ALIAS)
            fail_next_control(env, failure)
            seen.append(await raised_by(enter_and_exit(async_atomic())))
            state = executor.transaction
            seen.append(executor.depth)
            seen.append((len(state.atomic_blocks), len(state.savepoint_ids)))

    outer_error = await raised_by(outer())
    return FailedNestedEntry(seen[0], failure, seen[1], seen[2], outer_error, logged(env))


@dataclass(frozen=True)
class BrokenNestedEntry:
    error: BaseException | None
    outer_error: BaseException | None
    kinds: list[str]


async def nested_entry_in_a_broken_transaction(env: ExecEnv) -> BrokenNestedEntry:
    """A statement cancelled in the outer block breaks the transaction; the block catches the
    cancellation, then enters and exits a nested block normally, and exits normally itself."""
    seen: list[BaseException | None] = []

    async def outer() -> None:
        async with async_atomic():
            env.default.queue(asyncio.CancelledError())
            await raised_by(current_executor(ALIAS).fetch_all(SELECT, None))
            seen.append(await raised_by(enter_and_exit(async_atomic())))

    outer_error = await raised_by(outer())
    return BrokenNestedEntry(seen[0], outer_error, kinds(env))


# -- a BaseException on the exit path after a block error (Decision 9) -----------------------
@dataclass(frozen=True)
class InterruptedExit:
    error: BaseException | None
    interrupt: BaseException
    block_error: BaseException
    in_flight: int
    outer_error: BaseException | None = None


async def outermost_exit_interrupted_after_a_block_error(env: ExecEnv) -> InterruptedExit:
    """The block raises ``ValueError``; its ROLLBACK is interrupted by ``Interrupt``."""
    block_error = ValueError("block failed")
    interrupt = Interrupt("interrupted")

    async def body() -> None:
        async with async_atomic():
            fail_next_control(env, interrupt)
            raise block_error

    error = await raised_by(body())
    return InterruptedExit(error, interrupt, block_error, registry.in_flight(ALIAS))


async def nested_exit_interrupted_after_a_block_error(env: ExecEnv) -> InterruptedExit:
    """A nested block raises ``ValueError``; its ROLLBACK TO SAVEPOINT is interrupted by
    ``Interrupt``; the outer block catches what left the nested one and exits normally."""
    block_error = ValueError("block failed")
    interrupt = Interrupt("interrupted")
    seen: list[BaseException | None] = []

    async def inner() -> None:
        async with async_atomic():
            fail_next_control(env, interrupt)
            raise block_error

    async def outer() -> None:
        async with async_atomic():
            seen.append(await raised_by(inner()))

    outer_error = await raised_by(outer())
    return InterruptedExit(
        seen[0], interrupt, block_error, registry.in_flight(ALIAS), outer_error=outer_error
    )


# -- a RELEASE SAVEPOINT failure that is recovered -------------------------------------------
@dataclass(frozen=True)
class RecoveredRelease:
    error: BaseException | None
    failure: BaseException
    outer_error: BaseException | None
    hooks: list[str]
    logged: list[tuple[str, str | None]]


async def release_failing_and_recovered(env: ExecEnv) -> RecoveredRelease:
    """outer { hook "outer"; inner { hook "inner" } whose RELEASE fails with ``DatabaseError``
    (ROLLBACK TO and the second RELEASE succeed), caught } exits normally."""
    failure = DatabaseError("release failed")
    hooks: list[str] = []
    seen: list[BaseException | None] = []

    async def inner() -> None:
        async with async_atomic():
            await on_commit(hook_of("sync", hooks, "inner"))
            fail_next_control(env, failure)

    async def outer() -> None:
        async with async_atomic():
            await on_commit(hook_of("sync", hooks, "outer"))
            seen.append(await raised_by(inner()))

    outer_error = await raised_by(outer())
    return RecoveredRelease(seen[0], failure, outer_error, hooks, logged(env))


# -- hooks of a second alias ------------------------------------------------------------------
@dataclass(frozen=True)
class TwoAliases:
    after_other_block: list[str]
    """The hooks that had run when the ``other`` block exited (the ``default`` block still open)."""
    after_default_block: list[str]


async def hooks_of_a_block_on_another_alias() -> TwoAliases:
    """default { hook "default"; other { hook "other" } } - each alias's hooks run at the exit of
    its own outermost block."""
    hooks: list[str] = []
    async with async_atomic():
        await on_commit(hook_of("sync", hooks, "default"))
        async with async_atomic(using="other"):
            await on_commit(hook_of("sync", hooks, "other"), using="other")
        after_other_block = list(hooks)
    return TwoAliases(after_other_block, list(hooks))


# -- on_commit in a raw pin -------------------------------------------------------------------
async def on_commit_inside_a_raw_pin() -> tuple[list[str], list[str]]:
    """``on_commit`` in a raw ``pin()`` with no block: what had run right after the call, and
    after the pin."""
    hooks: list[str] = []
    async with pin(ALIAS):
        await on_commit(hook_of("sync", hooks, "now"))
        inside = list(hooks)
    return inside, list(hooks)

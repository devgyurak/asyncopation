"""Two ``pin()`` blocks on two aliases, run by two tasks that share ONE ``contextvars.Context`` (what
Django's ``_run_parallel`` does with the async receivers of one ``Signal.asend``, review M1 of #22).

Each block waits in the pool (``hold_borrows``) after ``pin()`` read the context's mapping, so the
second block to be handed its connection sets the mapping while the first block's entry is already
in the shared context (scenario *both entered*), or after the first block has been left (scenario
*stale snapshot*). Every function only observes and returns an outcome; the tests assert.

``owner_block_while_a_sibling_writes_back`` (review R1): the Context is not written by ``pin()``
but by a sibling task's code that copies it and writes the copy back
(``tests.support.executors.context_writers``).
"""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any

from asyncopation import ConcurrentQueryError
from asyncopation.connection import registry
from asyncopation.connection.executor import current_executor, pin
from tests.support.executors.context_writers import (
    OwnerAfterHop,
    make_writer,
    open_block_during_write,
    owner_after_hop,
    write_back,
)
from tests.support.executors.fakes import ExecEnv
from tests.support.executors.ops import raised_by

DEFAULT = "default"
OTHER = "other"
SELECT = "SELECT 1"

type Opener = Callable[[str], AbstractAsyncContextManager[Any]]


@dataclass(frozen=True)
class SeenInBlock:
    """What one block saw of its own alias."""

    pinned_at_entry: bool
    """``current_executor(alias).pinned`` right after the block was entered."""
    same_after_peer_entered: bool
    """``current_executor(alias)`` is still the executor of the entry once the peer block was
    entered too (the peer's entry must not drop this block's)."""
    pinned_after_peer_entered: bool


async def _block(
    open_block: Opener,
    alias: str,
    entered: dict[str, asyncio.Event],
    peer: str,
    seen: dict[str, SeenInBlock],
) -> None:
    async with open_block(alias):
        first = current_executor(alias)
        entered[alias].set()
        await entered[peer].wait()
        later = current_executor(alias)
        seen[alias] = SeenInBlock(first.pinned, later is first, later.pinned)


async def both_entered_in_one_context(
    env: ExecEnv, open_block: Opener = pin
) -> dict[str, SeenInBlock]:
    """Blocks on ``default`` and ``other`` in two tasks of one shared Context, both waiting in the
    pool before they set the mapping; once both are inside, each reads its alias's executor."""
    context = contextvars.copy_context()
    holds = {DEFAULT: env.default.hold_borrows(), OTHER: env.other.hold_borrows()}
    entered = {DEFAULT: asyncio.Event(), OTHER: asyncio.Event()}
    seen: dict[str, SeenInBlock] = {}
    tasks = [
        asyncio.create_task(_block(open_block, DEFAULT, entered, OTHER, seen), context=context),
        asyncio.create_task(_block(open_block, OTHER, entered, DEFAULT, seen), context=context),
    ]
    await holds[DEFAULT].wait_entered()
    await holds[OTHER].wait_entered()
    holds[DEFAULT].release()
    holds[OTHER].release()
    await asyncio.gather(*tasks)
    return seen


@dataclass(frozen=True)
class AfterStale:
    """The shared context after a block was left while its peer, which had read the mapping with
    that block's entry, still waited in the pool."""

    default_pinned: bool
    """``current_executor("default").pinned`` in the shared context once both blocks were left."""
    query_error: BaseException | None
    """What a query on ``default`` in a later task of the shared context raised."""
    rows: Any


async def _first(open_block: Opener, inside: asyncio.Event, may_leave: asyncio.Event) -> None:
    async with open_block(DEFAULT):
        inside.set()
        await may_leave.wait()


async def _second(open_block: Opener, first_inside: asyncio.Event) -> None:
    await first_inside.wait()
    async with open_block(OTHER):  # reads the mapping (with `default`'s entry), then waits
        pass


async def stale_snapshot_in_one_context(env: ExecEnv, open_block: Opener = pin) -> AfterStale:
    """The block on ``default`` is entered; the block on ``other`` reads the mapping and waits in
    the pool; the ``default`` block is left; then ``other`` gets its connection, sets the mapping,
    and is left."""
    context = contextvars.copy_context()
    hold = env.other.hold_borrows()
    inside, may_leave = asyncio.Event(), asyncio.Event()
    first = asyncio.create_task(_first(open_block, inside, may_leave), context=context)
    second = asyncio.create_task(_second(open_block, inside), context=context)
    await hold.wait_entered()
    may_leave.set()
    await first
    hold.release()
    await second
    pinned = context.run(current_executor, DEFAULT).pinned
    rows: list[Any] = []
    query = asyncio.create_task(_query(DEFAULT, rows), context=context)
    error = await raised_by(query)
    return AfterStale(pinned, error, rows)


async def _query(alias: str, rows: list[Any]) -> None:
    rows.extend(await current_executor(alias).fetch_all(SELECT, None))


@dataclass(frozen=True)
class SameAlias:
    """Two blocks on ``default`` in two tasks of one shared Context, both waiting in the pool after
    ``pin()`` read the mapping (no entry yet), handed their connections one after the other."""

    first_error: BaseException | None
    second_error: BaseException | None
    first_stays_pinned: bool
    """The first block's ``current_executor("default")`` is still its own pinned executor after
    the second block was refused (or left)."""
    released_at_refusal: list[bool]
    """The fake driver's own record, per connection it handed out, read in the refused task right
    after the ``ConcurrentQueryError`` (before any await): the refused block's connection is
    already back in the pool, not left to a finalizer."""
    released: list[bool]
    """The same record once both tasks ended."""
    registry_in_flight: int
    """The registry's in-flight units of ``default`` once both tasks ended."""


async def _same_alias_first(
    open_block: Opener, second_done: asyncio.Event, out: dict[str, Any]
) -> None:
    async with open_block(DEFAULT) as block:
        await second_done.wait()
        own = current_executor(DEFAULT)
        out["stays"] = own.pinned and (block is None or own is block)


async def _same_alias_second(
    env: ExecEnv, open_block: Opener, second_done: asyncio.Event, out: dict[str, Any]
) -> None:
    try:
        async with open_block(DEFAULT):
            pass
    except ConcurrentQueryError:
        out["released_at_refusal"] = env.default.released
        raise
    finally:
        second_done.set()


async def same_alias_in_one_context(env: ExecEnv, open_block: Opener = pin) -> SameAlias:
    """Both blocks read the mapping before either is handed its connection; the first enters,
    then the second gets its connection (and must be refused, not overwrite the first's entry).

    The order is the pool gate's: both wait on one ``asyncio.Event``, which wakes its waiters in
    the order they started waiting (the order the tasks were created), and the first runs from
    the gate to its mapping entry without an ``await``."""
    context = contextvars.copy_context()
    hold = env.default.hold_borrows()
    second_done = asyncio.Event()
    out: dict[str, Any] = {}
    first = asyncio.create_task(_same_alias_first(open_block, second_done, out), context=context)
    second = asyncio.create_task(
        _same_alias_second(env, open_block, second_done, out), context=context
    )
    await hold.wait_entered(2)
    hold.release()
    first_error = await raised_by(first)
    second_error = await raised_by(second)
    return SameAlias(
        first_error,
        second_error,
        out.get("stays", False),
        out.get("released_at_refusal", []),
        env.default.released,
        registry.in_flight(DEFAULT),
    )


async def owner_block_while_a_sibling_writes_back(
    env: ExecEnv, writer_kind: str, open_block: Opener = pin
) -> OwnerAfterHop:
    """Two tasks of one shared Context (review R1 of #22): task A starts a writer (a copy of the
    Context, written back when it returns); once it is in flight, task B opens a block on ``other``,
    lets the writer return and, after the write-back, uses its alias.

    The shared Context is copied inside the caller's own ``pin("default")`` (as the delete's
    ``Atomic`` is open around its sends): ``_pinned`` is set in it, so the writer's copy carries a
    mapping without B's entry."""
    out: dict[str, Any] = {}
    async with pin(DEFAULT):
        context = contextvars.copy_context()
        writer = make_writer(writer_kind)
        returned = asyncio.Event()
        hopping = asyncio.create_task(write_back(writer, returned), context=context)
        opening = asyncio.create_task(
            open_block_during_write(env.other, open_block, OTHER, writer, returned, out),
            context=context,
        )
        writer_error = await raised_by(hopping)
        block_error = await raised_by(opening)
    return owner_after_hop(out, writer_error, block_error)

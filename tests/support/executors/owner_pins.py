"""The owner of a block after a Context write-back dropped its mapping entry (review R1 of #22), and
the lifecycle of the per-task record of open pins (``asyncopation.connection.executor._live_pins``).

Drop scenarios run two tasks of one shared Context, copied inside the caller's own
``pin("default")`` (so ``_pinned`` is set in it): task A runs a writer
(``tests.support.executors.context_writers``) that copied the Context before task B opened
``async_atomic("other")`` and writes the copy back while B's block is open. Then B (the owner)
does one more thing, and the scenario reports what it saw. Every function only observes and
returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import contextvars
import weakref
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from asyncopation.connection import executor as executors
from asyncopation.connection import registry
from asyncopation.connection.executor import PinnedExecutor, current_executor, pin
from asyncopation.transaction import async_atomic, on_commit
from tests.support.executors.context_writers import UPDATE, make_writer, write_back
from tests.support.executors.fakes import ExecEnv
from tests.support.executors.ops import in_gather_child, raised_by
from tests.support.transaction.unit_records import LoopErrors, settle

DEFAULT = "default"
OTHER = "other"
SELECT = "SELECT 1"

type OwnerStep = Callable[[PinnedExecutor], Awaitable[None]]
type Step = Callable[[], Coroutine[Any, Any, None]]


def mapping_entry(alias: str) -> PinnedExecutor | None:
    """The current Context's mapping entry of ``alias`` (read without ``current_executor``, which
    would repair it)."""
    return executors._pinned.get().get(alias)


async def _query(alias: str) -> None:
    await current_executor(alias).fetch_all(SELECT, None)


@dataclass(frozen=True)
class DropErrors:
    writer: BaseException | None
    owner: BaseException | None
    third: BaseException | None = None


async def _after_a_drop(
    writer_kind: str,
    owner_step: OwnerStep,
    *,
    after_owner_block: Step | None = None,
    after_write_back: Step | None = None,
    third: Step | None = None,
) -> DropErrors:
    """The drop skeleton. ``owner_step(mine)`` runs in B's block right after the write-back (B has
    not asked for its executor since); ``after_owner_block`` runs in B once its block was left;
    ``after_write_back`` runs in A once its writer returned; ``third`` runs in a third task of the
    shared Context."""
    async with pin(DEFAULT):
        context = contextvars.copy_context()
        writer = make_writer(writer_kind)
        returned = asyncio.Event()

        async def hop() -> None:
            await write_back(writer, returned)
            if after_write_back is not None:
                await after_write_back()

        async def owner() -> None:
            try:
                await writer.started.wait()
                async with async_atomic(OTHER):
                    mine = current_executor(OTHER)
                    assert isinstance(mine, PinnedExecutor)
                    writer.release()
                    await returned.wait()
                    await owner_step(mine)
                if after_owner_block is not None:
                    await after_owner_block()
            finally:
                writer.release()

        hopping = asyncio.create_task(hop(), context=context)
        owning = asyncio.create_task(owner(), context=context)
        third_task = None if third is None else asyncio.create_task(third(), context=context)
        writer_error = await raised_by(hopping)
        owner_error = await raised_by(owning)
        third_error = None if third_task is None else await raised_by(third_task)
    return DropErrors(writer_error, owner_error, third_error)


# -- the owner's protection after a drop ----------------------------------------------------------
@dataclass(frozen=True)
class HookAfterDrop:
    ran_when_registered: list[str]
    """Hooks that had run when ``on_commit`` returned (inside the block)."""
    ran_after_block: list[str]
    """Hooks that had run once the block was left (committed)."""
    errors: DropErrors


async def on_commit_after_a_drop(env: ExecEnv, writer_kind: str) -> HookAfterDrop:
    """After the drop, B registers an ``on_commit`` hook for ``other``."""
    ran: list[str] = []
    seen: dict[str, list[str]] = {}

    async def register(mine: PinnedExecutor) -> None:
        await on_commit(lambda: ran.append("hook"), using=OTHER)
        seen["registered"] = list(ran)

    async def left() -> None:
        seen["left"] = list(ran)

    errors = await _after_a_drop(writer_kind, register, after_owner_block=left)
    return HookAfterDrop(seen.get("registered", ["<not reached>"]), seen.get("left", []), errors)


@dataclass(frozen=True)
class NestedAfterDrop:
    entry_restored: bool
    """Right after the nested block was entered, the mapping entry of ``other`` is B's executor
    again (before B asked for its executor)."""
    same_executor: bool
    """``current_executor("other")`` inside the nested block is B's executor."""
    borrowed: bool
    """Entering the nested block took a new connection."""
    errors: DropErrors


async def nested_block_after_a_drop(env: ExecEnv, writer_kind: str) -> NestedAfterDrop:
    """After the drop, B opens a nested ``async_atomic("other")``."""
    seen: dict[str, bool] = {}

    async def nest(mine: PinnedExecutor) -> None:
        borrows = env.other.borrows
        async with async_atomic(OTHER):
            seen["entry_restored"] = mapping_entry(OTHER) is mine
            seen["borrowed"] = env.other.borrows > borrows
            seen["same_executor"] = current_executor(OTHER) is mine

    errors = await _after_a_drop(writer_kind, nest)
    return NestedAfterDrop(
        seen.get("entry_restored", False),
        seen.get("same_executor", False),
        seen.get("borrowed", True),
        errors,
    )


@dataclass(frozen=True)
class ChildAfterRepair:
    child_error: BaseException | None
    """What a query on ``other`` in a task B created after its next statement raised."""
    errors: DropErrors


async def child_task_after_a_repair(env: ExecEnv, writer_kind: str) -> ChildAfterRepair:
    """After the drop, B runs a statement on ``other`` (through ``current_executor``), then creates
    a child task (a copy of B's Context) that queries ``other``."""
    seen: dict[str, BaseException | None] = {}

    async def statement_then_child(mine: PinnedExecutor) -> None:
        await current_executor(OTHER).execute(UPDATE, None)
        seen["child"] = await raised_by(asyncio.create_task(_query(OTHER)))

    errors = await _after_a_drop(writer_kind, statement_then_child)
    return ChildAfterRepair(seen.get("child"), errors)


# -- a second block on the owner's alias after a drop -------------------------------------------
@dataclass(frozen=True)
class SameAliasAfterDrop:
    refused: BaseException | None
    """What opening ``pin("other")`` in A (or a third task) raised once B's entry was dropped."""
    own_pin_of_attempter: Any
    """``_own_pin("other")`` in the attempting task right before its attempt (B's pin is a
    sibling's there, never its own)."""
    owner_still_mine: bool
    """B's ``current_executor("other")`` is still its executor after that attempt."""
    released: list[bool]
    """The fake driver's record of the connections handed out on ``other``."""
    errors: DropErrors


async def _attempt(seen: dict[str, Any], attempted: asyncio.Event) -> None:
    try:
        seen["own_pin"] = executors._own_pin(OTHER)
        seen["refused"] = await raised_by(_enter_and_leave(OTHER))
    finally:
        attempted.set()


async def _enter_and_leave(alias: str) -> None:
    async with pin(alias):
        pass


async def same_alias_block_after_a_drop(
    env: ExecEnv, writer_kind: str, who: str
) -> SameAliasAfterDrop:
    """Once A's write-back dropped B's entry (and before B asks for its executor again), ``who``
    (``"writer_task"``: A itself; ``"third_task"``: another task of the shared Context) opens a
    block on ``other``; then B looks at its executor."""
    attempted = asyncio.Event()
    write_returned = asyncio.Event()
    seen: dict[str, Any] = {}

    async def wait_then_look(mine: PinnedExecutor) -> None:
        await attempted.wait()
        seen["still_mine"] = current_executor(OTHER) is mine

    async def from_writer() -> None:
        await _attempt(seen, attempted)

    async def mark_returned() -> None:
        write_returned.set()

    async def from_third() -> None:
        await write_returned.wait()
        await _attempt(seen, attempted)

    match who:
        case "writer_task":
            errors = await _after_a_drop(writer_kind, wait_then_look, after_write_back=from_writer)
        case "third_task":
            errors = await _after_a_drop(
                writer_kind, wait_then_look, after_write_back=mark_returned, third=from_third
            )
        case _:
            raise ValueError(who)
    return SameAliasAfterDrop(
        seen.get("refused"),
        seen.get("own_pin", "<not reached>"),
        seen.get("still_mine", False),
        env.other.released,
        errors,
    )


@dataclass(frozen=True)
class RefusedAtEntry:
    """A second ``pin("other")`` in the shared Context while the owner's entry is dropped and the
    pool is exhausted (every later checkout of ``other`` stops at the gate, as a pool of
    ``max_size=1`` whose only connection the owner holds)."""

    error: BaseException | None
    checkout_attempted: bool
    """The second ``pin()`` asked the pool for a connection (it would have waited there)."""
    released: list[bool]
    errors: DropErrors


async def _first_of(task: asyncio.Task[Any], hold: Any) -> None:
    """Wait until ``task`` ended or a checkout stands at ``hold``, whichever comes first."""
    gate = asyncio.ensure_future(hold.wait_entered())
    try:
        await asyncio.wait({task, gate}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        gate.cancel()


async def same_alias_block_with_an_exhausted_pool(env: ExecEnv, writer_kind: str) -> RefusedAtEntry:
    """Once A's write-back dropped B's entry, a new task of the shared Context (started by A) opens
    ``pin("other")`` while the pool has no connection left. The pool gate is opened again afterwards, whatever happened."""
    attempted = asyncio.Event()
    seen: dict[str, Any] = {}

    async def wait(mine: PinnedExecutor) -> None:
        await attempted.wait()

    async def attempt() -> None:
        hold = env.other.hold_borrows()
        borrows = env.other.borrows
        task = asyncio.current_task()
        assert task is not None
        # A task of the same shared Context (a third receiver of the send).
        trying = asyncio.create_task(_enter_and_leave(OTHER), context=task.get_context())
        try:
            await _first_of(trying, hold)
            seen["attempted"] = env.other.borrows > borrows or hold.entered > 0
        finally:
            hold.release()
            seen["error"] = await raised_by(trying)
            env.other.borrow_hold = None
            attempted.set()

    errors = await _after_a_drop(writer_kind, wait, after_write_back=attempt)
    return RefusedAtEntry(
        seen.get("error"), seen.get("attempted", True), env.other.released, errors
    )


# -- the lifecycle of `_live_pins` ----------------------------------------------------------------
def live_pins() -> dict[int, dict[str, Any]]:
    """A copy of ``_live_pins`` (Context id -> alias -> weak reference)."""
    return {key: dict(pins) for key, pins in executors._live_pins.items()}


@dataclass(frozen=True)
class LivePins:
    inside: dict[int, dict[str, Any]]
    after: dict[int, dict[str, Any]]


async def live_pins_around_a_block() -> LivePins:
    """``_live_pins`` inside a ``pin("default")`` block and after it (the executor is kept alive,
    so only the block's exit can remove its entry)."""
    async with pin(DEFAULT) as executor:
        inside = live_pins()
    after = live_pins()
    del executor
    return LivePins(inside, after)


async def _pinning_generator() -> AsyncGenerator[PinnedExecutor]:
    async with pin(DEFAULT) as executor:
        yield executor


async def live_pins_after_an_exit_in_another_task() -> LivePins:
    """An async generator holds a pin; another task finalizes it (what the loop does with an
    abandoned generator). The executor is kept alive."""
    generator = _pinning_generator()
    executor = await anext(generator)
    inside = live_pins()
    await in_gather_child(generator.aclose())
    after = live_pins()
    del executor
    return LivePins(inside, after)


@dataclass(frozen=True)
class Abandoned:
    inside: dict[int, dict[str, Any]]
    settled: bool
    """The task was collected, its pin returned and ``_live_pins`` emptied (after ``gc``)."""
    task_collected: bool
    context_collected: bool
    """The abandoned task's Context (the ``_live_pins`` key's object) was collected too."""
    after: dict[int, dict[str, Any]]
    in_flight: int


async def abandoned_task_holding_an_open_pin(env: ExecEnv) -> Abandoned:
    """A task enters ``pin("default")`` and waits on an event only it references: it is never
    resumed. Once nothing else references the task, garbage collection takes it (the loop then
    finalizes the pin's generator in a task of its own)."""
    entered = asyncio.Event()
    contexts: list[weakref.ref[contextvars.Context]] = []

    async def abandoned() -> None:
        never = asyncio.Event()
        running = asyncio.current_task()
        assert running is not None
        contexts.append(weakref.ref(running.get_context()))
        del running
        manager = pin(DEFAULT)  # kept by the frame: the pin stays open while the task lives
        await manager.__aenter__()
        entered.set()
        await never.wait()

    errors = LoopErrors()  # "Task was destroyed but it is pending!" lands there
    try:
        task = asyncio.create_task(abandoned())
        await entered.wait()
        inside = live_pins()
        task_ref = weakref.ref(task)
        del task

        def gone() -> bool:
            return (
                task_ref() is None and not executors._live_pins and registry.in_flight(DEFAULT) == 0
            )

        settled = await settle(gone)
        context_collected = await settle(lambda: contexts[0]() is None)
    finally:
        errors.close()
    return Abandoned(
        inside,
        settled,
        task_ref() is None,
        context_collected,
        live_pins(),
        registry.in_flight(DEFAULT),
    )


@dataclass(frozen=True)
class ForeignEntry:
    """What the current task (no block of its own) makes of a ``_live_pins`` entry under its own
    Context's id that points at an open pin of a task that does not run in that Context."""

    owner_gone: bool
    """The foreign pin's owner task was collected (the ``"dead"`` case)."""
    own_pin: Any
    """``_own_pin("other")`` in the current task."""
    current_is_foreign: bool
    """``current_executor("other")`` is the foreign executor."""
    current_pinned: bool
    pin_error: BaseException | None
    """What opening ``pin("other")`` in the current task raised (a sibling's pin refuses)."""
    pin_was_foreign: bool
    """The executor that ``pin("other")`` yielded is the foreign one."""


async def _hold_open(
    alias: str, held: list[PinnedExecutor], entered: asyncio.Event, may_leave: asyncio.Event
) -> None:
    async with pin(alias) as executor:
        held.append(executor)
        entered.set()
        await may_leave.wait()


async def _open_and_return(alias: str) -> tuple[Any, PinnedExecutor]:
    """Enter ``pin(alias)`` and end the task with the block still open (the manager is returned,
    so that the block can be left later from another task)."""
    manager = pin(alias)
    executor = await manager.__aenter__()
    return manager, executor


async def _pin_seen(alias: str, seen: dict[str, Any]) -> None:
    async with pin(alias) as executor:
        seen["pinned"] = executor


async def entry_under_the_context_id(env: ExecEnv, owner_kind: str) -> ForeignEntry:
    """``owner_kind``: ``"other_context"`` - a live task in a Context of its own holds
    ``pin("other")`` open; ``"dead"`` - a task opened ``pin("other")`` and ended with the block
    open, and was collected (its pin stays open). ``_live_pins`` then gets an entry under the
    current task's Context id pointing at that pin (what a reused id would look like); the current
    task asks for its own pin, its executor, and opens ``pin("other")``."""
    task = asyncio.current_task()
    assert task is not None
    key = id(task.get_context())
    may_leave = asyncio.Event()
    holder: asyncio.Task[Any] | None = None
    manager: Any = None
    match owner_kind:
        case "other_context":
            entered = asyncio.Event()
            held: list[PinnedExecutor] = []
            holder = asyncio.create_task(_hold_open(OTHER, held, entered, may_leave))
            await entered.wait()
            foreign = held[0]
        case "dead":
            opener = asyncio.create_task(_open_and_return(OTHER))
            manager, foreign = await opener
            del opener
            # The loop still queues callbacks naming the finished task: run it until they ran.
            await settle(lambda: foreign._owner() is None)
        case _:
            raise ValueError(owner_kind)
    seen: dict[str, Any] = {}
    try:
        executors._live_pins[key] = {OTHER: weakref.ref(foreign)}
        own = executors._own_pin(OTHER)
        current = current_executor(OTHER)
        pin_error = await raised_by(_pin_seen(OTHER, seen))
        outcome = ForeignEntry(
            foreign._owner() is None,
            own,
            current is foreign,
            current.pinned,
            pin_error,
            seen.get("pinned") is foreign,
        )
    finally:
        executors._live_pins.pop(key, None)
        may_leave.set()
        if holder is not None:
            await holder
        if manager is not None:
            await manager.__aexit__(None, None, None)
    return outcome


async def _pin_and_query(alias: str) -> None:
    async with pin(alias):
        await current_executor(alias).fetch_all(SELECT, None)


async def live_pins_after_blocks_end(shape: str) -> LivePins:
    """``_live_pins`` once the blocks of ``shape`` ended: ``"nested"`` - ``pin("default")`` inside
    ``pin("default")`` inside ``pin("other")`` in this task; ``"gather"`` - two ``gather`` children,
    each opening its own block (``default``, ``other``) and querying in it."""
    match shape:
        case "nested":
            async with pin(OTHER), pin(DEFAULT), pin(DEFAULT):
                inside = live_pins()
        case "gather":
            inside = {}
            await asyncio.gather(_pin_and_query(DEFAULT), _pin_and_query(OTHER))
        case _:
            raise ValueError(shape)
    return LivePins(inside, live_pins())


# -- the owner is held weakly ------------------------------------------------------------------
async def abandoned_owner_is_collectable(env: ExecEnv) -> bool:
    """ADR-0011 Decision 5 for the per-task record: a task that opened a pin and was never resumed
    is collected (its weak reference is dead after ``gc``)."""
    return (await abandoned_task_holding_an_open_pin(env)).task_collected

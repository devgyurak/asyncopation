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
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from asyncopation import ConcurrentQueryError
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
class KeptByTheHandler:
    kept: list[str]
    """What the exception handler was told about the tasks that it keeps."""
    returned: bool
    """The connection went back to the pool and ``_live_pins`` is empty, with the task still kept."""


async def abandoned_task_kept_by_the_error_handler(env: ExecEnv) -> KeptByTheHandler:
    """As `abandoned_task_holding_an_open_pin`, but the loop's exception handler keeps what it is told, the
    task included, as an error reporter may. Since Python 3.15 a weak reference without a callback, such as the pin's to its owner, still sees that task."""
    entered = asyncio.Event()

    async def abandoned() -> None:
        manager = pin(DEFAULT)
        await manager.__aenter__()
        entered.set()
        await asyncio.Event().wait()

    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    told: list[dict[str, Any]] = []
    loop.set_exception_handler(lambda _loop, context: told.append(context))
    try:
        task = asyncio.create_task(abandoned())
        await entered.wait()
        del task
        returned = await settle(
            lambda: not executors._live_pins and registry.in_flight(DEFAULT) == 0
        )
    finally:
        loop.set_exception_handler(previous)
    return KeptByTheHandler([context["message"] for context in told if "task" in context], returned)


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


@asynccontextmanager
async def _foreign_open_pin(owner_kind: str) -> AsyncGenerator[PinnedExecutor]:
    """An open ``pin("other")`` whose owner is not the current task: ``"other_context"`` - a live
    task in a Context of its own holds it; ``"dead"`` - a task opened it, ended with the block
    open and was collected. The block is left afterwards."""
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
    try:
        yield foreign
    finally:
        may_leave.set()
        if holder is not None:
            await holder
        if manager is not None:
            await manager.__aexit__(None, None, None)


def _context_key() -> int:
    task = asyncio.current_task()
    assert task is not None
    return id(task.get_context())


async def entry_under_the_context_id(env: ExecEnv, owner_kind: str) -> ForeignEntry:
    """``_live_pins`` gets an entry under the current task's Context id pointing at the open pin
    of ``_foreign_open_pin(owner_kind)`` (what a reused id would look like); the current task asks
    for its own pin, its executor, and opens ``pin("other")``."""
    key = _context_key()
    seen: dict[str, Any] = {}
    async with _foreign_open_pin(owner_kind) as foreign:
        try:
            executors._live_pins[key] = {OTHER: weakref.ref(foreign)}
            own = executors._own_pin(OTHER)
            current = current_executor(OTHER)
            pin_error = await raised_by(_pin_seen(OTHER, seen))
            return ForeignEntry(
                foreign._owner() is None,
                own,
                current is foreign,
                current.pinned,
                pin_error,
                seen.get("pinned") is foreign,
            )
        finally:
            executors._live_pins.pop(key, None)


@dataclass(frozen=True)
class SnapshotUnderReusedId:
    owner_gone: bool
    snapshot_has_other: bool
    """``pinned_snapshot()`` returned an entry of ``other``."""
    repaired: bool
    """The foreign pin was put into the current task's mapping."""


def _drop_entry(alias: str, executor: PinnedExecutor) -> None:
    current = executors._pinned.get()
    if current.get(alias) is executor:
        executors._pinned.set(MappingProxyType({k: v for k, v in current.items() if k != alias}))


async def pinned_snapshot_with_an_entry_under_the_context_id(
    env: ExecEnv, owner_kind: str
) -> SnapshotUnderReusedId:
    """The same foreign entry under the current task's Context id; the current task (whose
    mapping has no entry of ``other``) takes a ``pinned_snapshot()``, as a ``SendSignal`` does."""
    key = _context_key()
    async with _foreign_open_pin(owner_kind) as foreign:
        try:
            executors._live_pins[key] = {OTHER: weakref.ref(foreign)}
            snapshot = executors.pinned_snapshot()
            return SnapshotUnderReusedId(
                foreign._owner() is None,
                OTHER in snapshot,
                executors._pinned.get().get(OTHER) is foreign,
            )
        finally:
            executors._live_pins.pop(key, None)
            _drop_entry(OTHER, foreign)  # whatever a wrong repair put there


class PoppingDict(dict[Any, Any]):
    """``setdefault`` returns the per-Context dict, then the key is gone: what another row's weakref
    callback does when a collection runs between ``setdefault`` and the store (it deletes an
    emptied per-Context dict)."""

    def setdefault(self, key: Any, default: Any = None) -> Any:
        value = super().setdefault(key, default)
        self.pop(key, None)
        return value


@dataclass(frozen=True)
class RowAfterRace:
    rows_inside: int
    own_pin_found: bool
    """``_own_pin("default")`` inside the block is its executor (found through the row)."""


async def pin_whose_context_dict_was_popped_before_the_store() -> RowAfterRace:
    """``_live_pins`` is replaced (for the block only, restored afterwards) by a ``PoppingDict``;
    the block's row must be in it anyway."""
    previous = executors._live_pins
    executors._live_pins = PoppingDict()
    try:
        async with pin(DEFAULT) as executor:
            return RowAfterRace(len(executors._live_pins), executors._own_pin(DEFAULT) is executor)
    finally:
        executors._live_pins = previous


async def current_executor_from_a_thread(alias: str, how: str) -> tuple[bool, Any]:
    """Inside ``pin(alias)``: ``current_executor(alias)`` called in a worker thread with a copy of
    the Context (``"to_thread"``: ``asyncio.to_thread``; ``"run_in_executor"``:
    ``loop.run_in_executor(None, copy_context().run, ...)``). Whether it returned the block's
    executor, and what it raised."""
    seen: dict[str, Any] = {}

    def look() -> None:
        try:
            seen["executor"] = current_executor(alias)
        except Exception as exc:
            seen["error"] = exc

    async with pin(alias) as mine:
        match how:
            case "to_thread":
                await asyncio.to_thread(look)
            case "run_in_executor":
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(None, contextvars.copy_context().run, look)
            case _:
                raise ValueError(how)
        return seen.get("executor") is mine, seen.get("error")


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


# -- a sibling of the owner after a drop (final review of #22) --------------------------------------
@dataclass(frozen=True)
class SiblingQuery:
    error: BaseException | None
    """What a query on ``other`` in A (or a third task) raised once B's entry was dropped."""
    owner_still_mine: bool
    errors: DropErrors


async def sibling_query_after_a_drop(env: ExecEnv, writer_kind: str, who: str) -> SiblingQuery:
    """Once A's write-back dropped B's entry (and before B asks for its executor again), ``who``
    (``"writer_task"`` or ``"third_task"``) queries ``other``: the alias of B's open block, in the
    same Context. Then B looks at its executor."""
    queried, write_returned = asyncio.Event(), asyncio.Event()
    seen: dict[str, Any] = {}

    async def wait_then_look(mine: PinnedExecutor) -> None:
        await queried.wait()
        seen["still_mine"] = current_executor(OTHER) is mine

    async def query() -> None:
        try:
            seen["error"] = await raised_by(_query(OTHER))
        finally:
            queried.set()

    async def mark_returned() -> None:
        write_returned.set()

    async def from_third() -> None:
        await write_returned.wait()
        await query()

    match who:
        case "writer_task":
            errors = await _after_a_drop(writer_kind, wait_then_look, after_write_back=query)
        case "third_task":
            errors = await _after_a_drop(
                writer_kind, wait_then_look, after_write_back=mark_returned, third=from_third
            )
        case _:
            raise ValueError(who)
    return SiblingQuery(seen.get("error"), seen.get("still_mine", False), errors)


@dataclass(frozen=True)
class SiblingDuringPoolWait:
    entry_erased: bool
    """Y's mapping entry was gone from the shared Context when X got its connection (the scenario
    is what it claims)."""
    x_error: BaseException | None
    """What X's ``pin("other")`` raised after its pool wait."""
    y_still_pinned: bool
    released_at_refusal: list[bool]
    """The fake driver's record of ``other`` read in X right after its ``ConcurrentQueryError``
    (before any await): X's connection is already back, Y's still held."""
    released: list[bool]
    errors: tuple[BaseException | None, BaseException | None]
    """Of the writer task and of Y."""


async def _enter_and_record(alias: str, driver: Any, seen: dict[str, Any]) -> None:
    """``pin(alias)``; on a ``ConcurrentQueryError`` the driver's release record is read at once."""
    try:
        async with pin(alias):
            pass
    except ConcurrentQueryError:
        seen["released_at_refusal"] = driver.released
        raise


async def record_block(
    alias: str, inside: asyncio.Event, may_leave: asyncio.Event, seen: dict[str, Any]
) -> None:
    """``pin(alias)`` held until ``may_leave``: the executor goes to ``seen["block"]``; ``inside``
    is set once entered (or once the attempt failed); ``seen["still_pinned"]`` records whether the
    block's executor was still its own when it was released."""
    try:
        async with pin(alias) as mine:
            seen["block"] = mine
            inside.set()
            await may_leave.wait()
            seen["still_pinned"] = current_executor(alias) is mine and mine.pinned
    finally:
        inside.set()


async def sibling_pinned_during_the_pool_wait(
    env: ExecEnv, writer_kind: str
) -> SiblingDuringPoolWait:
    """Three tasks of one shared Context: A's writer copies the Context; X opens ``pin("other")``
    (nothing to refuse yet) and waits in the pool; Y pins ``other`` on another connection; A's
    write-back erases Y's entry; then X gets its connection and re-checks."""
    seen: dict[str, Any] = {}
    y_inside, y_may_leave = asyncio.Event(), asyncio.Event()
    async with pin(DEFAULT):
        context = contextvars.copy_context()
        writer = make_writer(writer_kind)
        returned = asyncio.Event()
        hold = env.other.hold_borrows()
        hopping = asyncio.create_task(write_back(writer, returned), context=context)
        try:
            await writer.started.wait()
            waiting = asyncio.create_task(
                _enter_and_record(OTHER, env.other, seen), context=context
            )
            await hold.wait_entered()
            env.other.borrow_hold = None  # Y's checkout is not held: it gets its connection first
            sibling = asyncio.create_task(
                record_block(OTHER, y_inside, y_may_leave, seen), context=context
            )
            await y_inside.wait()
            writer.release()
            await returned.wait()
            seen["erased"] = context.run(mapping_entry, OTHER) is None
            hold.release()
            x_error = await raised_by(waiting)
        finally:
            hold.release()
            writer.release()
            y_may_leave.set()
        y_error = await raised_by(sibling)
        writer_error = await raised_by(hopping)
    return SiblingDuringPoolWait(
        seen.get("erased", False),
        x_error,
        seen.get("still_pinned", False),
        seen.get("released_at_refusal", []),
        env.other.released,
        (writer_error, y_error),
    )


@dataclass(frozen=True)
class ClosedOverOpen:
    closed_entry_back: bool
    """After the write-back the shared mapping holds Z (closed) for ``other`` while Y's block is
    open (the scenario is what it claims)."""
    error: BaseException | None
    """What a new ``pin("other")`` in the shared Context raised."""
    checkout_attempted: bool
    y_still_pinned: bool
    errors: tuple[BaseException | None, BaseException | None]
    """Of the writer task and of Y."""


async def closed_entry_written_back_over_a_sibling_s_pin(
    env: ExecEnv, writer_kind: str
) -> ClosedOverOpen:
    """In one shared Context: P holds ``pin("other")`` (Z); A's writer copies the Context (with Z);
    P leaves Z; Y pins ``other``; A's write-back puts the closed Z back over Y's entry; then a new
    task of the Context opens ``pin("other")``."""
    seen: dict[str, Any] = {}
    z_inside, z_may_leave = asyncio.Event(), asyncio.Event()
    y_inside, y_may_leave = asyncio.Event(), asyncio.Event()
    async with pin(DEFAULT):
        context = contextvars.copy_context()
        writer = make_writer(writer_kind)
        returned = asyncio.Event()
        z_seen: dict[str, Any] = {}
        holder = asyncio.create_task(
            record_block(OTHER, z_inside, z_may_leave, z_seen), context=context
        )
        try:
            await z_inside.wait()
            hopping = asyncio.create_task(write_back(writer, returned), context=context)
            await writer.started.wait()
            z_may_leave.set()
            await raised_by(holder)
            sibling = asyncio.create_task(
                record_block(OTHER, y_inside, y_may_leave, seen), context=context
            )
            await y_inside.wait()
            writer.release()
            await returned.wait()
            entry = context.run(mapping_entry, OTHER)
            seen["closed_back"] = (
                entry is z_seen.get("block") and entry is not None and entry.closed
            )
            borrows = env.other.borrows
            attempt = asyncio.create_task(_enter_and_leave(OTHER), context=context)
            error = await raised_by(attempt)
            attempted = env.other.borrows > borrows
        finally:
            z_may_leave.set()
            writer.release()
            y_may_leave.set()
        y_error = await raised_by(sibling)
        writer_error = await raised_by(hopping)
    return ClosedOverOpen(
        seen.get("closed_back", False),
        error,
        attempted,
        seen.get("still_pinned", False),
        (writer_error, y_error),
    )


DRIVERS_CLOSED_MESSAGE = executors._DRIVERS_CLOSED_MESSAGE
CLOSED_MESSAGE = executors._CLOSED_MESSAGE


@dataclass(frozen=True)
class DriversClosedAfterDrop:
    statement_error: BaseException | None
    """What B's statement on ``other`` raised once ``close()`` gave up on its pin (after the
    drop)."""
    errors: DropErrors


async def drivers_closed_after_a_drop(env: ExecEnv, writer_kind: str) -> DriversClosedAfterDrop:
    """After the drop, ``close()`` gives up on the open pins of the loop (``registry.close_pins``,
    as ``close(timeout)`` does when its wait runs out); then B runs a statement on ``other``."""
    seen: dict[str, BaseException | None] = {}
    loop = asyncio.get_running_loop()

    async def give_up_then_run(mine: PinnedExecutor) -> None:
        registry.close_pins(loop)
        seen["statement"] = await raised_by(current_executor(OTHER).execute(UPDATE, None))

    try:
        errors = await _after_a_drop(writer_kind, give_up_then_run)
    finally:
        registry._pins_closed.discard(loop)  # close() itself would clear it when it finishes
    return DriversClosedAfterDrop(seen.get("statement"), errors)


# -- third review of #22 ---------------------------------------------------------------------------
@dataclass(frozen=True)
class NestedUnderStale:
    stale_over_mine: bool
    """When the owner nested, the shared mapping held a CLOSED pin Z of ``other`` over the owner's
    own open pin (the scenario is what it claims)."""
    borrowed: bool
    """Entering the nested block took a second connection."""
    same_executor: bool
    owner_error: BaseException | None


async def owner_nests_under_a_closed_stale_entry(
    env: ExecEnv, writer_kind: str
) -> NestedUnderStale:
    """In one shared Context: P holds ``pin("other")`` (Z); A's writer copies the Context (with
    Z); P leaves Z; the owner O pins ``other``; A's write-back puts the closed Z back over O's
    entry; then O opens a nested ``async_atomic("other")``."""
    seen: dict[str, Any] = {}
    z_seen: dict[str, Any] = {}
    z_inside, z_may_leave = asyncio.Event(), asyncio.Event()
    o_inside, o_may_nest = asyncio.Event(), asyncio.Event()

    async def owner() -> None:
        try:
            async with pin(OTHER) as mine:
                o_inside.set()
                await o_may_nest.wait()
                z = z_seen.get("block")
                seen["stale"] = mapping_entry(OTHER) is z and z is not None and z.closed
                borrows = env.other.borrows
                async with async_atomic(OTHER):
                    seen["borrowed"] = env.other.borrows > borrows
                    seen["same"] = current_executor(OTHER) is mine
        finally:
            o_inside.set()

    async with pin(DEFAULT):
        context = contextvars.copy_context()
        writer = make_writer(writer_kind)
        returned = asyncio.Event()
        holder = asyncio.create_task(
            record_block(OTHER, z_inside, z_may_leave, z_seen), context=context
        )
        try:
            await z_inside.wait()
            hopping = asyncio.create_task(write_back(writer, returned), context=context)
            await writer.started.wait()
            z_may_leave.set()
            await raised_by(holder)
            owning = asyncio.create_task(owner(), context=context)
            await o_inside.wait()
            writer.release()
            await returned.wait()
        finally:
            z_may_leave.set()
            writer.release()
            o_may_nest.set()
        owner_error = await raised_by(owning)
        await raised_by(hopping)
    return NestedUnderStale(
        seen.get("stale", False), seen.get("borrowed", True), seen.get("same", False), owner_error
    )


@dataclass(frozen=True)
class ChildBeforeRepair:
    child_error: BaseException | None
    child_pinned: bool
    """The child's ``current_executor("other").pinned``."""
    errors: DropErrors


async def child_task_created_right_after_a_drop(
    env: ExecEnv, writer_kind: str
) -> ChildBeforeRepair:
    """Right after the drop - before the owner asks for its executor again - the owner creates a
    child task (a copy of its Context, which has no entry of ``other`` now) that queries
    ``other``."""
    seen: dict[str, Any] = {}

    async def child() -> None:
        executor = current_executor(OTHER)
        seen["pinned"] = executor.pinned
        await executor.fetch_all(SELECT, None)

    async def create_child(mine: PinnedExecutor) -> None:
        seen["child"] = await raised_by(asyncio.create_task(child()))

    errors = await _after_a_drop(writer_kind, create_child)
    return ChildBeforeRepair(seen.get("child"), seen.get("pinned", True), errors)


# -- fourth review of #22 --------------------------------------------------------------------------
@dataclass(frozen=True)
class ThreadView:
    """What a worker thread (no running loop) with a copy of the Context makes of a pin of
    ``default`` that the copy holds."""

    is_owner: bool
    """``pin._is_owner()`` in the thread."""
    check_error: BaseException | None
    """What ``pin.check_owner()`` raised in the thread."""
    current_is_pin: bool
    """``current_executor("default")`` in the thread is that pin (not a borrowed executor)."""


async def thread_view_of_a_pin(env: ExecEnv, state: str) -> ThreadView:
    """``state``: ``"open"`` - the Context is copied inside ``pin("default")`` and the thread runs
    while the block is open; ``"closed"`` - copied inside the block, the thread runs after it was
    left (the copy holds the closed pin, as a child's copy would, ADR-0001 Decision 5)."""
    seen: dict[str, Any] = {}

    def look(executor: PinnedExecutor) -> None:
        seen["is_owner"] = executor._is_owner()
        try:
            executor.check_owner()
        except ConcurrentQueryError as exc:
            seen["check"] = exc
        seen["current_is_pin"] = current_executor(DEFAULT) is executor

    loop = asyncio.get_running_loop()
    match state:
        case "open":
            async with pin(DEFAULT) as executor:
                context = contextvars.copy_context()
                await loop.run_in_executor(None, context.run, look, executor)
        case "closed":
            async with pin(DEFAULT) as executor:
                context = contextvars.copy_context()
            await loop.run_in_executor(None, context.run, look, executor)
        case _:
            raise ValueError(state)
    return ThreadView(
        seen.get("is_owner", True), seen.get("check"), seen.get("current_is_pin", False)
    )


@dataclass(frozen=True)
class NewerRow:
    row_kept: bool
    """The newer pin's row is still in ``_live_pins`` afterwards."""
    own_pin_found: bool
    """``_own_pin("default")`` is the newer pin afterwards."""


async def _closed_executor() -> PinnedExecutor:
    async with pin(DEFAULT) as executor:
        pass
    return executor


async def older_executor_untracked_under_the_newer_pin_s_key(env: ExecEnv) -> NewerRow:
    """An older executor (opened and left in another task) whose ``_context_key`` is that of the
    current task's Context (what a reused Context id looks like) is untracked while the current
    task holds a newer pin of the same alias: the newer row must stay."""
    older = await asyncio.create_task(_closed_executor())
    async with pin(DEFAULT) as newer:
        older._context_key = _context_key()
        executors._untrack(older)
        row = executors._live_pins.get(_context_key(), {}).get(DEFAULT)
        return NewerRow(row is not None and row() is newer, executors._own_pin(DEFAULT) is newer)


async def stale_reference_dropped_under_the_newer_pin_s_key(env: ExecEnv) -> NewerRow:
    """A weak-reference callback of an older row (a reference that is not the current row's) runs
    for the same key and alias while the current task holds a newer pin: the newer row must
    stay. The callback is called directly (``_drop_ref`` with a stale reference)."""
    older = await asyncio.create_task(_closed_executor())
    stale = weakref.ref(older)
    async with pin(DEFAULT) as newer:
        executors._drop_ref(_context_key(), DEFAULT, stale)
        row = executors._live_pins.get(_context_key(), {}).get(DEFAULT)
        return NewerRow(row is not None and row() is newer, executors._own_pin(DEFAULT) is newer)


async def context_of_a_collected_owner_with_a_live_pin(env: ExecEnv) -> tuple[bool, bool]:
    """A task opens ``pin("other")``, ends with the block open and is collected, while the
    executor and the block's manager stay referenced here. Whether the owner is gone, and whether
    the owner's Context was collected too (the executor references it weakly only)."""
    contexts: list[weakref.ref[contextvars.Context]] = []

    async def opener() -> tuple[Any, PinnedExecutor]:
        running = asyncio.current_task()
        assert running is not None
        contexts.append(weakref.ref(running.get_context()))
        del running
        return await _open_and_return(OTHER)

    task = asyncio.create_task(opener())
    manager, executor = await task
    del task
    try:
        owner_gone = await settle(lambda: executor._owner() is None)
        context_gone = await settle(lambda: contexts[0]() is None)
    finally:
        await manager.__aexit__(None, None, None)
    return owner_gone, context_gone

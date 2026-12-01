"""``run_core`` of a ``SendSignal`` whose real ``django.dispatch.Signal`` has two async receivers
that open ``async_atomic`` blocks (review M1 of #22). ``Signal.asend`` runs its async receivers
through ``_run_parallel``: ``TaskGroup`` children that share ONE copy of the caller's Context, which
is copied back into the caller's context afterwards. Over the gated recording drivers of
``compile_env`` (aliases ``default`` and ``other``, no database). Every function only observes and
returns an outcome; the tests assert.

Review R1: a receiver that awaits code copying the shared Context and writing the copy back (a
nested ``Signal.asend``, ``sync_to_async``: ``tests.support.executors.context_writers``) next to a
receiver that opens a block on ``other``. The caller's part runs in a child task, so that what the
send leaves in the caller's context never reaches the test's own task."""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass, field
from typing import Any

from django.dispatch import Signal

from asyncopation import ConcurrentQueryError
from asyncopation.connection import executor as executors
from asyncopation.connection.executor import current_executor, pin
from asyncopation.engine.runner import Core, SendSignal, run_core
from asyncopation.transaction import async_atomic
from harness.catalog.models import Book
from tests.support.engine.evaluate import ALIAS, CompileEnv
from tests.support.executors.context_writers import (
    UPDATE,
    ContextWriter,
    OwnerAfterHop,
    make_writer,
    open_block_during_write,
    owner_after_hop,
    write_back,
)
from tests.support.executors.ops import in_gather_child, raised_by
from tests.support.executors.owner_pins import record_block

OTHER = "other"
SELECT = "SELECT 1"


def _sending(signal: Signal) -> Core[Any]:
    return (yield SendSignal(signal, Book, {}))


def _signal(*receivers: Any) -> Signal:
    signal = Signal()
    for receiver in receivers:
        signal.connect(receiver, weak=False)
    return signal


@dataclass
class ReceiverBlocks:
    """What each receiver saw of its own alias once both receivers were inside their blocks."""

    pinned_at_entry: dict[str, bool] = field(default_factory=dict)
    same_after_peer_entered: dict[str, bool] = field(default_factory=dict)
    pinned_after_peer_entered: dict[str, bool] = field(default_factory=dict)
    error: BaseException | None = None


async def receivers_in_blocks_on_two_aliases(env: CompileEnv) -> ReceiverBlocks:
    """Receiver A opens ``async_atomic("default")``, receiver B ``async_atomic("other")``; both wait
    in the pool after ``pin()`` read the (shared) mapping, then both enter."""
    record = ReceiverBlocks()
    entered = {ALIAS: asyncio.Event(), OTHER: asyncio.Event()}
    holds = {ALIAS: env.default.hold_borrows(), OTHER: env.other.hold_borrows()}

    async def in_block(alias: str, peer: str) -> None:
        async with async_atomic(alias):
            first = current_executor(alias)
            record.pinned_at_entry[alias] = first.pinned
            entered[alias].set()
            await entered[peer].wait()
            later = current_executor(alias)
            record.same_after_peer_entered[alias] = later is first
            record.pinned_after_peer_entered[alias] = later.pinned

    async def on_default(**kwargs: Any) -> None:
        await in_block(ALIAS, OTHER)

    async def on_other(**kwargs: Any) -> None:
        await in_block(OTHER, ALIAS)

    async def releaser() -> None:
        await holds[ALIAS].wait_entered()
        await holds[OTHER].wait_entered()
        holds[ALIAS].release()
        holds[OTHER].release()

    release = asyncio.ensure_future(releaser())
    try:
        await run_core(_sending(_signal(on_default, on_other)), ALIAS)
    except Exception as exc:
        record.error = exc
    await release
    return record


@dataclass(frozen=True)
class AfterSignal:
    """The caller's context once ``run_core`` of the ``SendSignal`` returned."""

    error: BaseException | None
    """What ``run_core`` raised."""
    default_pinned: bool
    """``current_executor("default").pinned`` in the caller's task afterwards."""
    query_error: BaseException | None
    """What a query on ``default`` in the caller's task raised afterwards."""
    rows: list[Any]


async def receiver_block_left_while_a_sibling_waits(env: CompileEnv) -> AfterSignal:
    """Receiver A is inside ``async_atomic("default")``; receiver B opens ``async_atomic("other")``,
    reads the shared mapping (with A's open pin) and waits in the pool; A leaves its block; then B
    gets its connection, enters and leaves. Afterwards the caller queries ``default``."""
    hold = env.other.hold_borrows()
    a_inside, a_may_leave, a_left = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def first(**kwargs: Any) -> None:
        async with async_atomic(ALIAS):
            a_inside.set()
            await a_may_leave.wait()
        a_left.set()

    async def second(**kwargs: Any) -> None:
        await a_inside.wait()
        async with async_atomic(OTHER):
            pass

    async def conductor() -> None:
        await hold.wait_entered()
        a_may_leave.set()
        await a_left.wait()
        hold.release()

    conducting = asyncio.ensure_future(conductor())
    error = await raised_by(run_core(_sending(_signal(first, second)), ALIAS))
    await conducting
    pinned = current_executor(ALIAS).pinned
    rows: list[Any] = []
    query_error = await raised_by(_fetch_into(rows))
    return AfterSignal(error, pinned, query_error, rows)


async def _fetch_into(rows: list[Any]) -> None:
    rows.extend(await current_executor(ALIAS).fetch_all(SELECT, None))


@dataclass(frozen=True)
class SiblingQuery:
    """A receiver's query on ``default`` while its sibling receiver's ``async_atomic("default")``
    block is open (limitation (a) of review M1: one shared Context)."""

    signal_error: BaseException | None
    sibling_saw_pinned: bool
    sibling_error: BaseException | None


async def sibling_queries_inside_a_receiver_s_block(env: CompileEnv) -> SiblingQuery:
    """Receiver A holds ``async_atomic("default")`` open until its sibling B has queried
    ``default``; B records what it got."""
    a_inside, b_done = asyncio.Event(), asyncio.Event()
    seen: dict[str, Any] = {}

    async def opens_block(**kwargs: Any) -> None:
        async with async_atomic(ALIAS):
            a_inside.set()
            await b_done.wait()

    async def queries(**kwargs: Any) -> None:
        await a_inside.wait()
        executor = current_executor(ALIAS)
        seen["pinned"] = executor.pinned
        seen["error"] = await raised_by(executor.fetch_all(SELECT, None))
        b_done.set()

    error = await raised_by(run_core(_sending(_signal(opens_block, queries)), ALIAS))
    return SiblingQuery(error, seen["pinned"], seen["error"])


@dataclass
class SameAliasReceivers:
    """Two async receivers of one send that both open ``async_atomic("default")``."""

    error: BaseException | None = None
    """What the send raised (the refused receiver's error propagates out of ``asend``)."""
    first_stayed_pinned: bool = False
    released_at_refusal: list[bool] = field(default_factory=list)
    """The fake driver's own record, per connection it handed out on ``default``, read in the
    refused receiver right after the ``ConcurrentQueryError`` (before any await)."""
    released: list[bool] = field(default_factory=list)
    """The same record once the send ended."""


async def receivers_in_blocks_on_the_same_alias(env: CompileEnv) -> SameAliasReceivers:
    """Both receivers read the shared mapping (no entry yet) and wait in the pool; the first is
    handed its connection and enters, then the second is handed its own (re-review N1).

    The order is the pool gate's (one ``asyncio.Event`` wakes its waiters in the order they
    waited: the receivers' order). ``first_stayed_pinned`` is read once the second was refused;
    Django's ``TaskGroup`` then cancels the first receiver, whose block ends as any cancelled
    block does (not asserted here)."""
    record = SameAliasReceivers()
    hold = env.default.hold_borrows()
    second_done = asyncio.Event()

    async def first(**kwargs: Any) -> None:
        async with async_atomic(ALIAS):
            await second_done.wait()
            record.first_stayed_pinned = current_executor(ALIAS).pinned

    async def second(**kwargs: Any) -> None:
        try:
            async with async_atomic(ALIAS):
                pass
        except ConcurrentQueryError:
            record.released_at_refusal = env.default.released
            raise
        finally:
            second_done.set()

    async def releaser() -> None:
        await hold.wait_entered(2)
        hold.release()

    release = asyncio.ensure_future(releaser())
    try:
        await run_core(_sending(_signal(first, second)), ALIAS)
    except Exception as exc:
        record.error = exc
    await release
    record.released = env.default.released
    return record


@dataclass(frozen=True)
class SentWithWriteBack:
    """A send whose receiver A ran a writer while its sibling receiver B had a block open."""

    send_error: BaseException | None
    """What ``run_core`` raised."""
    owner: OwnerAfterHop
    """What B saw of its own alias after A's write-back."""


async def receiver_block_while_a_sibling_receiver_writes_back(
    env: CompileEnv, writer_kind: str
) -> SentWithWriteBack:
    """Drop: receiver A starts a writer; once it is in flight, receiver B opens
    ``async_atomic("other")``, lets the writer return and, after the write-back, uses ``other``.
    The send runs inside the caller's ``async_atomic("default")`` (the delete's ``Atomic``), so
    ``_pinned`` is set in the Context the receivers share and the writer's copy carries it."""
    writer = make_writer(writer_kind)
    returned = asyncio.Event()
    out: dict[str, Any] = {}
    errors: dict[str, BaseException | None] = {}

    async def hopping(**kwargs: Any) -> None:
        errors["writer"] = await raised_by(write_back(writer, returned))

    async def opening(**kwargs: Any) -> None:
        errors["block"] = await raised_by(
            open_block_during_write(env.other, async_atomic, OTHER, writer, returned, out)
        )

    async def caller() -> BaseException | None:
        async with async_atomic(ALIAS):
            return await raised_by(run_core(_sending(_signal(hopping, opening)), ALIAS))

    send_error = await asyncio.create_task(caller())
    owner = owner_after_hop(out, errors.get("writer"), errors.get("block"))
    return SentWithWriteBack(send_error, owner)


@dataclass(frozen=True)
class CallerAfterSend:
    """The caller's context once the send returned (and the caller's own block, if any, ended)."""

    send_error: BaseException | None
    writer_error: BaseException | None
    other_pinned: bool
    """``current_executor("other").pinned`` in the caller's task afterwards."""
    query_error: BaseException | None
    """What a query on ``other`` in the caller's task raised afterwards."""
    rows: list[Any]


def _caller_block(in_block: bool) -> AbstractAsyncContextManager[Any]:
    return async_atomic(ALIAS) if in_block else nullcontext()


def _closed_block_written_back(
    writer: ContextWriter,
    errors: dict[str, BaseException | None],
    after_write_back: Callable[[], Awaitable[None]] | None = None,
) -> Signal:
    """A signal with receiver A (starts the writer once B is inside its block) and receiver B
    (``async_atomic("other")``, left once the writer took its copy; the writer returns after).
    ``after_write_back`` runs in A once the (reviving) write-back happened."""
    in_block = asyncio.Event()

    async def hopping(**kwargs: Any) -> None:
        await in_block.wait()
        errors["writer"] = await raised_by(writer.run())
        if after_write_back is not None:
            await after_write_back()

    async def opening(**kwargs: Any) -> None:
        try:
            async with async_atomic(OTHER):
                in_block.set()
                await writer.started.wait()
        finally:
            writer.release()  # after the block was left (or failed)

    return _signal(hopping, opening)


async def _after_send(
    send: Any, in_block: bool, errors: dict[str, BaseException | None]
) -> CallerAfterSend:
    async with _caller_block(in_block):
        send_error = await raised_by(send)
    other_pinned = current_executor(OTHER).pinned
    rows: list[Any] = []
    query_error = await raised_by(_fetch_other_into(rows))
    return CallerAfterSend(send_error, errors.get("writer"), other_pinned, query_error, rows)


async def receiver_block_closed_before_a_sibling_receiver_s_write_back(
    env: CompileEnv, writer_kind: str, in_block: bool
) -> CallerAfterSend:
    """Revive through ``SendSignal``: A's writer copies the shared Context while B's block on
    ``other`` is open and writes the copy back after B left it; ``asend`` then copies the shared
    Context into the caller's. The caller runs the send inside ``async_atomic("default")`` when
    ``in_block``; afterwards it queries ``other``."""
    writer = make_writer(writer_kind)
    errors: dict[str, BaseException | None] = {}
    signal = _closed_block_written_back(writer, errors)
    send = run_core(_sending(signal), ALIAS)
    return await asyncio.create_task(_after_send(send, in_block, errors))


async def user_awaited_asend_after_a_closed_block_written_back(
    env: CompileEnv, writer_kind: str, in_block: bool = False
) -> CallerAfterSend:
    """The same revive for a ``Signal.asend`` the user awaits themselves (no ``SendSignal``, so no
    asyncopation code runs around the send): the documented limit of ADR-0013 Decision 10 - the
    closed pin stays in the caller's context and the caller's next query on ``other`` raises
    ``ConcurrentQueryError`` (loudly, never a silent borrow)."""
    writer = make_writer(writer_kind)
    errors: dict[str, BaseException | None] = {}
    signal = _closed_block_written_back(writer, errors)
    send = signal.asend(sender=None)
    return await asyncio.create_task(_after_send(send, in_block, errors))


async def _fetch_other_into(rows: list[Any]) -> None:
    rows.extend(await current_executor(OTHER).fetch_all(SELECT, None))


@dataclass(frozen=True)
class SyncNextToBlock:
    """A send with a plain sync receiver and an async receiver that opens a block on ``other``
    (control of review R1: Django awaits the sync receivers before it starts the async ones)."""

    sync_ran: bool
    still_mine: bool
    """The async receiver's ``current_executor("other")`` after its statement is its entry's."""
    statement_borrowed: bool
    after: CallerAfterSend


async def sync_receiver_next_to_a_receiver_s_block(env: CompileEnv) -> SyncNextToBlock:
    """The send runs inside the caller's ``async_atomic("default")``; afterwards the caller
    queries ``other``."""
    seen: dict[str, Any] = {}

    def plain(**kwargs: Any) -> None:
        seen["sync_ran"] = True

    async def opening(**kwargs: Any) -> None:
        async with async_atomic(OTHER):
            mine = current_executor(OTHER)
            borrows = env.other.borrows
            await mine.execute(UPDATE, None)
            seen["statement_borrowed"] = env.other.borrows > borrows
            seen["still_mine"] = current_executor(OTHER) is mine

    send = run_core(_sending(_signal(plain, opening)), ALIAS)
    after = await asyncio.create_task(_after_send(send, True, {}))
    return SyncNextToBlock(
        seen.get("sync_ran", False),
        seen.get("still_mine", False),
        seen.get("statement_borrowed", True),
        after,
    )


@dataclass(frozen=True)
class SharedCallerAfterSend:
    """The Context shared by the ``SendSignal`` caller and a sibling task once the send returned:
    the sibling had a block on ``other`` open when the send started, left it during the send and
    opened one on ``default`` (still open) during the send."""

    send_error: BaseException | None
    sibling_error: BaseException | None
    opened_in_mapping: bool
    """The shared mapping's entry of ``default`` is the sibling's block opened during the send
    (read directly: ``current_executor`` in a task of this Context finds the block through
    ``_live_pins`` anyway)."""
    child_query_error: BaseException | None
    """What a query on ``default`` raised in a task the caller created after the send (a copy of
    the Context, which sees the sibling's block only through the mapping)."""
    closed_pinned: bool
    """The caller's ``current_executor("other").pinned``: the sibling's block left during the send
    is back in the shared mapping."""
    query_error: BaseException | None
    """What the caller's query on ``other`` raised afterwards."""


async def send_from_a_context_shared_with_a_pinning_sibling(
    env: CompileEnv,
) -> SharedCallerAfterSend:
    """The caller and the sibling run in one Context (two tasks). The send's only receiver holds
    the send open until the sibling has left its ``other`` block and entered a ``default`` block;
    the sibling stays in it until the caller has looked at the shared mapping."""
    context = contextvars.copy_context()
    has_other, receiver_running, changed, checked = (asyncio.Event() for _ in range(4))
    seen: dict[str, Any] = {}

    async def receiver(**kwargs: Any) -> None:
        receiver_running.set()
        await changed.wait()

    async def sibling() -> None:
        try:
            async with pin(OTHER):
                has_other.set()
                await receiver_running.wait()
            async with pin(ALIAS) as opened:
                seen["opened"] = opened
                changed.set()
                await checked.wait()
        finally:
            has_other.set()
            changed.set()

    async def caller() -> BaseException | None:
        try:
            await has_other.wait()
            error = await raised_by(run_core(_sending(_signal(receiver)), ALIAS))
            seen["opened_in_mapping"] = executors._pinned.get().get(ALIAS) is seen.get("opened")
            child = asyncio.create_task(_fetch_into([]))
            seen["child_query_error"] = await raised_by(child)
            seen["closed_pinned"] = current_executor(OTHER).pinned
            rows: list[Any] = []
            seen["query_error"] = await raised_by(_fetch_other_into(rows))
            return error
        finally:
            checked.set()

    sibling_task = asyncio.create_task(sibling(), context=context)
    send_error = await asyncio.create_task(caller(), context=context)
    sibling_error = await raised_by(sibling_task)
    return SharedCallerAfterSend(
        send_error,
        sibling_error,
        seen.get("opened_in_mapping", False),
        seen.get("child_query_error"),
        seen.get("closed_pinned", True),
        seen.get("query_error"),
    )


@dataclass(frozen=True)
class InheritedClosedPin:
    """A task that inherited a CLOSED pin X of ``other`` (created inside its parent's block, which
    ended before the task ran) runs a send; a receiver pins ``other`` during it (allowed: X is
    closed) and leaves its block (ADR-0001 Decision 5 against ``restore_pinned``)."""

    send_error: BaseException | None
    receiver_pinned: bool
    """The receiver's block was opened (on a connection of its own)."""
    still_x: bool
    """The task's ``current_executor("other")`` is X after the send."""
    query_error: BaseException | None
    """What the task's next query on ``other`` raised (X is closed: an error, never a borrow)."""


async def send_from_a_task_with_an_inherited_closed_pin(env: CompileEnv) -> InheritedClosedPin:
    seen: dict[str, Any] = {}
    may_run = asyncio.Event()

    async def receiver(**kwargs: Any) -> None:
        async with pin(OTHER) as executor:
            seen["receiver_pinned"] = executor.pinned and executor is not seen["x"]

    async def child() -> InheritedClosedPin:
        await may_run.wait()
        send_error = await raised_by(run_core(_sending(_signal(receiver)), ALIAS))
        current = current_executor(OTHER)
        rows: list[Any] = []
        query_error = await raised_by(_fetch_other_into(rows))
        return InheritedClosedPin(
            send_error,
            seen.get("receiver_pinned", False),
            current is seen["x"],
            query_error,
        )

    async def parent() -> asyncio.Task[InheritedClosedPin]:
        async with pin(OTHER) as x:
            seen["x"] = x
            inheriting = asyncio.create_task(child())
        may_run.set()
        return inheriting

    inheriting = await asyncio.create_task(parent())
    return await inheriting


@dataclass(frozen=True)
class SiblingReceiverQuery:
    send_error: BaseException | None
    query_error: BaseException | None
    """What receiver A's query on ``other`` raised after its write-back dropped the entry of
    receiver B's open ``async_atomic("other")`` (one shared Context)."""


async def receiver_queries_the_alias_of_a_sibling_s_dropped_block(
    env: CompileEnv, writer_kind: str
) -> SiblingReceiverQuery:
    """Receiver A starts a writer; once it is in flight, receiver B opens ``async_atomic("other")``
    and lets the writer return; after the write-back (B's entry dropped), A queries ``other``
    while B's block is still open. The send runs inside the caller's ``async_atomic("default")``."""
    writer = make_writer(writer_kind)
    returned, queried = asyncio.Event(), asyncio.Event()
    seen: dict[str, BaseException | None] = {}

    async def hopping(**kwargs: Any) -> None:
        try:
            await write_back(writer, returned)
            seen["query"] = await raised_by(_fetch_other_into([]))
        finally:
            queried.set()

    async def opening(**kwargs: Any) -> None:
        try:
            await writer.started.wait()
            async with async_atomic(OTHER):
                writer.release()
                await queried.wait()
        finally:
            writer.release()

    async def caller() -> BaseException | None:
        async with async_atomic(ALIAS):
            return await raised_by(run_core(_sending(_signal(hopping, opening)), ALIAS))

    send_error = await asyncio.create_task(caller())
    return SiblingReceiverQuery(send_error, seen.get("query"))


@dataclass(frozen=True)
class InheritedOpenPin:
    """A child task that inherited its parent's OPEN pin X of ``other`` runs a send; the parent's
    block closes during the send (ADR-0001 Decision 5 against ``restore_pinned``)."""

    send_error: BaseException | None
    still_x: bool
    """The child's ``current_executor("other")`` is X after the send."""
    x_closed: bool
    query_error: BaseException | None
    """What the child's next query on ``other`` raised (X is closed: an error, never a borrow)."""


async def child_with_an_inherited_pin_closed_during_its_send(
    env: CompileEnv, reused_id: bool = False
) -> InheritedOpenPin:
    """``reused_id``: once the parent's block closed (its row is gone), X's ``_context_key`` is set
    to the id of the child's Context - what a reused id of the parent's collected Context would
    look like; only the identity of X's Context tells them apart."""
    seen: dict[str, Any] = {}
    receiver_running, parent_left = asyncio.Event(), asyncio.Event()

    async def receiver(**kwargs: Any) -> None:
        receiver_running.set()
        await parent_left.wait()  # the parent's block closes during the send
        if reused_id:
            seen["x"]._context_key = seen["child_context_id"]

    async def child() -> InheritedOpenPin:
        running = asyncio.current_task()
        assert running is not None
        seen["child_context_id"] = id(running.get_context())
        del running
        try:
            send_error = await raised_by(run_core(_sending(_signal(receiver)), ALIAS))
        finally:
            receiver_running.set()
        current = current_executor(OTHER)
        query_error = await raised_by(_fetch_other_into([]))
        x = seen["x"]
        return InheritedOpenPin(send_error, current is x, x.closed, query_error)

    async def parent() -> asyncio.Task[InheritedOpenPin]:
        try:
            async with async_atomic(OTHER):
                seen["x"] = current_executor(OTHER)
                inheriting = asyncio.create_task(child())
                await receiver_running.wait()
        finally:
            parent_left.set()
        return inheriting

    inheriting = await asyncio.create_task(parent())
    return await inheriting


@dataclass(frozen=True)
class ClosedBeforeTheSend:
    """A task S runs a send in a Context whose mapping holds a CLOSED pin Z of ``other`` that a task
    of that same Context opened (its block was exited by a finalizer in another task, so the entry
    stayed); a receiver pins ``other`` during the send and leaves its block."""

    closed_entry_before: bool
    """Z (closed) was in the shared mapping when S started (the scenario is what it claims)."""
    z_of_this_context: bool
    """Z was opened by a task of S's Context (it is not an inherited pin of another Context)."""
    send_error: BaseException | None
    receiver_pinned: bool
    z_in_mapping: bool
    """S's mapping still holds Z after the send."""
    query_error: BaseException | None
    """What S's query on ``other`` raised afterwards (Z is closed: an error, never a borrow)."""


async def _pinning_generator(alias: str) -> AsyncGenerator[Any]:
    async with pin(alias) as executor:
        yield executor


async def _open_in_generator(kept: list[Any]) -> None:
    generator = _pinning_generator(OTHER)
    kept.append(await anext(generator))
    kept.append(generator)


async def send_with_a_closed_pin_of_this_context(env: CompileEnv) -> ClosedBeforeTheSend:
    context = contextvars.copy_context()
    kept: list[Any] = []
    seen: dict[str, Any] = {}
    await asyncio.create_task(_open_in_generator(kept), context=context)  # O: a task of C
    z, generator = kept
    await in_gather_child(generator.aclose())  # the exit runs in another Context
    entry = context.run(executors._pinned.get).get(OTHER)

    async def receiver(**kwargs: Any) -> None:
        async with pin(OTHER) as executor:
            seen["receiver_pinned"] = executor.pinned and executor is not z

    async def sibling() -> ClosedBeforeTheSend:
        send_error = await raised_by(run_core(_sending(_signal(receiver)), ALIAS))
        in_mapping = executors._pinned.get().get(OTHER) is z
        query_error = await raised_by(_fetch_other_into([]))
        return ClosedBeforeTheSend(
            entry is z and z.closed,
            z._context_key == id(context),
            send_error,
            seen.get("receiver_pinned", False),
            in_mapping,
            query_error,
        )

    return await asyncio.create_task(sibling(), context=context)


# -- third review of #22 ---------------------------------------------------------------------------
class ReceiverFailed(Exception):
    """Raised by a receiver after a reviving write-back."""


async def raising_receiver_after_a_reviving_write_back(
    env: CompileEnv, writer_kind: str
) -> CallerAfterSend:
    """The revive of ``receiver_block_closed_before_a_sibling_receiver_s_write_back`` (caller not
    in a block), but receiver A raises once its write-back put B's closed pin back: ``asend``
    raises, after ``_run_parallel`` copied the shared Context into the caller's."""
    writer = make_writer(writer_kind)
    errors: dict[str, BaseException | None] = {}

    async def fail() -> None:
        raise ReceiverFailed("after the write-back")

    signal = _closed_block_written_back(writer, errors, fail)
    send = run_core(_sending(signal), ALIAS)
    return await asyncio.create_task(_after_send(send, False, errors))


async def cancelled_send_after_a_reviving_write_back(
    env: CompileEnv, writer_kind: str
) -> CallerAfterSend:
    """The same, but receiver A waits forever after its write-back and the caller's task is
    cancelled during the send (the caller catches the cancellation, then looks at its context)."""
    writer = make_writer(writer_kind)
    errors: dict[str, BaseException | None] = {}
    written_back, never = asyncio.Event(), asyncio.Event()

    async def hang() -> None:
        written_back.set()
        await never.wait()

    signal = _closed_block_written_back(writer, errors, hang)
    caller = asyncio.create_task(_after_send(run_core(_sending(signal), ALIAS), False, errors))
    await written_back.wait()
    caller.cancel()
    return await caller


class OneShotReceiver:
    """An async receiver connected weakly (Django keeps a ``WeakMethod``): its first call drops
    the only strong reference to it, so it dies as soon as nothing else holds the bound method."""

    def __init__(self, calls: list[str], keep: list[Any]) -> None:
        self.calls = calls
        self.keep = keep

    async def receive(self, **kwargs: Any) -> None:
        self.calls.append("called")
        self.keep.clear()


def _two_sends(signal: Signal) -> Generator[Any, Any, None]:
    yield SendSignal(signal, Book, {})  # the answer (receiver, response) pairs is not kept
    yield SendSignal(signal, Book, {})


async def weak_receiver_dropped_in_its_first_call(env: CompileEnv) -> list[str]:
    """Two ``SendSignal`` of one core; the weak receiver drops its last strong reference during
    the first. Refcounting alone collects it once nothing holds the first send's answer (no
    ``gc.collect``): Django's own loop would not call it again."""
    calls: list[str] = []
    keep: list[Any] = []
    keep.append(OneShotReceiver(calls, keep))
    signal = Signal()
    signal.connect(keep[0].receive)  # weak
    await run_core(_two_sends(signal), ALIAS)
    return calls


async def _pinning(alias: str) -> AsyncGenerator[Any]:
    async with pin(alias) as executor:
        yield executor


@dataclass(frozen=True)
class LeftOpen:
    send_error: BaseException | None
    other_pinned: bool
    query_error: BaseException | None


async def receiver_leaves_its_pin_open_after_the_send(env: CompileEnv) -> LeftOpen:
    """A receiver opens ``pin("other")`` in an async generator and returns with the generator
    suspended (the block stays open past the send); the caller then queries ``other``. The
    generator is closed afterwards."""
    kept: list[Any] = []

    async def receiver(**kwargs: Any) -> None:
        generator = _pinning(OTHER)
        kept.append(generator)
        kept.append(await anext(generator))

    async def caller() -> LeftOpen:
        send_error = await raised_by(run_core(_sending(_signal(receiver)), ALIAS))
        pinned = current_executor(OTHER).pinned
        query_error = await raised_by(_fetch_other_into([]))
        return LeftOpen(send_error, pinned, query_error)

    try:
        return await asyncio.create_task(caller())
    finally:
        await in_gather_child(kept[0].aclose())


@dataclass(frozen=True)
class RevivedForSibling:
    send_error: BaseException | None
    writer_error: BaseException | None
    saw_closed_entry: bool
    """Receiver C's mapping held a closed pin of ``other`` when it queried (the scenario is what
    it claims: the write-back revived B's closed pin in the shared Context)."""
    query_error: BaseException | None
    """What C's query on ``other`` raised."""


async def sibling_receiver_queries_a_revived_closed_pin(
    env: CompileEnv, writer_kind: str
) -> RevivedForSibling:
    """Inside one send: receiver A's write-back puts receiver B's closed pin of ``other`` back into
    the shared Context; receiver C (same Context) then queries ``other``."""
    writer = make_writer(writer_kind)
    errors: dict[str, BaseException | None] = {}
    written_back = asyncio.Event()
    seen: dict[str, Any] = {}

    async def mark() -> None:
        written_back.set()

    async def querying(**kwargs: Any) -> None:
        await written_back.wait()
        entry = executors._pinned.get().get(OTHER)
        seen["closed"] = entry is not None and entry.closed
        seen["query"] = await raised_by(_fetch_other_into([]))

    signal = _closed_block_written_back(writer, errors, mark)
    signal.connect(querying, weak=False)
    send_error = await asyncio.create_task(raised_by(run_core(_sending(signal), ALIAS)))
    return RevivedForSibling(
        send_error, errors.get("writer"), seen.get("closed", False), seen.get("query")
    )


@dataclass(frozen=True)
class DeleteReceivers:
    entry_before_send: bool
    """The deleting core's entry of ``default`` was in its mapping right before its own send (a
    sibling's write-back dropped it: ``False`` - the scenario is what it claims)."""
    core_error: BaseException | None
    query_error: BaseException | None
    """What the delete's receiver's query on ``default`` raised."""
    block_error: BaseException | None
    """What the delete's receiver's ``async_atomic("default")`` raised."""


async def _enter_atomic(alias: str) -> None:
    async with async_atomic(alias):
        pass


async def delete_core_in_a_receiver_after_a_sibling_s_write_back(
    env: CompileEnv, writer_kind: str
) -> DeleteReceivers:
    """Receiver R1 of an outer send runs a delete-like core (``Atomic``: a statement, then its own
    ``SendSignal``); receiver R2 (same Context) runs a writer whose copy predates R1's block and
    which writes back while R1's statement is in flight. The delete's receiver then queries
    ``default`` and opens a block on it."""
    from asyncopation.engine.compiled import ResultKind
    from asyncopation.engine.runner import Atomic, Compile, Execute

    outer, inner = Signal(), Signal()
    writer = make_writer(writer_kind)
    returned = asyncio.Event()
    seen: dict[str, Any] = {}

    async def inner_receiver(**kwargs: Any) -> None:
        seen["query"] = await raised_by(_fetch_into([]))
        seen["block"] = await raised_by(_enter_atomic(ALIAS))

    def delete_like() -> Generator[Any, Any, None]:
        compiled = yield Compile(Book.objects.all().query, ResultKind.SINGLE)
        yield Execute(compiled)
        seen["entry_before_send"] = executors._pinned.get().get(ALIAS) is not None
        yield SendSignal(inner, Book, {})

    def core() -> Generator[Any, Any, Any]:
        return (yield Atomic(delete_like()))

    async def r1(**kwargs: Any) -> None:
        await writer.started.wait()
        seen["core"] = await raised_by(run_core(core(), ALIAS))

    async def r2(**kwargs: Any) -> None:
        await write_back(writer, returned)

    inner.connect(inner_receiver, weak=False)
    outer.connect(r1, weak=False)
    outer.connect(r2, weak=False)

    async def send_outer() -> BaseException | None:
        # A block before the send (as in any request that used one): `_pinned` is set in this
        # task's Context, so the writer's copy carries the mapping its write-back puts back.
        await _enter_atomic(OTHER)
        return await raised_by(outer.asend(sender=None))

    hold = env.default.hold_statements()
    send = asyncio.create_task(send_outer())
    try:
        await hold.wait_entered()
        writer.release()
        await returned.wait()
    finally:
        env.default.hold = None
        hold.release()
        writer.release()
    await raised_by(send)
    return DeleteReceivers(
        seen.get("entry_before_send", True), seen.get("core"), seen.get("query"), seen.get("block")
    )


@dataclass(frozen=True)
class LeakedOverOwner:
    entry_was_foreign: bool
    """The owner's mapping entry of ``other`` was the leaked (open) block of another task when the
    owner looked (the scenario is what it claims)."""
    current_is_mine: bool
    query_error: BaseException | None
    """What the owner's query inside its own block raised."""
    entry_repaired: bool
    """After that, the owner's mapping entry is its own pin again (tasks it creates inherit it)."""
    nested_error: BaseException | None = None
    """``nest_first``: what the owner's nested ``pin("other")`` raised."""
    nested_is_mine: bool = False
    """``nest_first``: the nested block yielded the owner's own executor (no second pin)."""


async def _nested_pin(alias: str, seen: dict[str, Any], mine: Any) -> None:
    async with pin(alias) as nested:
        seen["nested_is_mine"] = nested is mine


async def leaked_receiver_block_over_the_owner_s_entry(
    env: CompileEnv, nest_first: bool = False
) -> LeakedOverOwner:
    """Outer send, two receivers in one Context: S awaits a nested send whose receiver opens
    ``pin("other")`` in an async generator and leaves it suspended (a leaked open block); O opens
    its own ``pin("other")`` after the nested send copied the Context. The nested write-back puts
    the leaked block over O's entry; O then asks for its executor and queries (``nest_first``:
    O first opens a nested ``pin("other")``, before anything else repaired its entry). The leaked
    generator is closed afterwards."""
    outer, inner = Signal(), Signal()
    copied, opened, returned = asyncio.Event(), asyncio.Event(), asyncio.Event()
    kept: list[Any] = []
    seen: dict[str, Any] = {}

    async def leaker(**kwargs: Any) -> None:
        copied.set()
        await opened.wait()
        generator = _pinning(OTHER)
        kept.append(generator)
        await anext(generator)

    async def sender(**kwargs: Any) -> None:
        try:
            await inner.asend(sender=None)
        finally:
            returned.set()

    async def owner(**kwargs: Any) -> None:
        await copied.wait()
        async with pin(OTHER) as mine:
            opened.set()
            await returned.wait()
            entry = executors._pinned.get().get(OTHER)
            seen["foreign"] = entry is not mine and entry is not None and not entry.closed
            if nest_first:
                seen["nested"] = await raised_by(_nested_pin(OTHER, seen, mine))
            seen["mine"] = current_executor(OTHER) is mine
            seen["query"] = await raised_by(_fetch_other_into([]))
            seen["repaired"] = executors._pinned.get().get(OTHER) is mine

    inner.connect(leaker, weak=False)
    outer.connect(sender, weak=False)
    outer.connect(owner, weak=False)
    try:
        await asyncio.create_task(raised_by(outer.asend(sender=None)))
    finally:
        await in_gather_child(kept[0].aclose())
    return LeakedOverOwner(
        seen.get("foreign", False),
        seen.get("mine", False),
        seen.get("query"),
        seen.get("repaired", False),
        seen.get("nested"),
        seen.get("nested_is_mine", False),
    )


# -- fourth review of #22: the pre-send repair (b2) and a limit of the merge (b4) -----------------
@dataclass(frozen=True)
class ReceiversOfARepairedSend:
    scenario: bool
    """The write-back did what the scenario claims (see each scenario)."""
    send_error: BaseException | None
    errors: dict[str, BaseException | None]
    """What the send's receiver got: ``"query <alias>"`` / ``"block <alias>"`` -> the error."""


def _receiver_trying(aliases: tuple[str, ...], errors: dict[str, BaseException | None]) -> Any:
    async def receiver(**kwargs: Any) -> None:
        for alias in aliases:
            errors[f"query {alias}"] = await raised_by(
                current_executor(alias).fetch_all(SELECT, None)
            )
            errors[f"block {alias}"] = await raised_by(_enter_atomic(alias))

    return receiver


async def _shared_context() -> contextvars.Context:
    """A copy of this task's Context in which ``_pinned`` is set (a block was opened and left
    before, as in any request that used one), so a writer's copy carries the mapping."""
    await _enter_atomic(OTHER)
    return contextvars.copy_context()


async def stale_closed_entry_over_the_caller_s_pin(
    env: CompileEnv, writer_kind: str
) -> ReceiversOfARepairedSend:
    """(i) In one shared Context: P holds ``pin("other")`` (Z); A's writer copies the Context (with
    Z); P leaves Z; the caller R pins ``other`` (X); A's write-back puts the closed Z over X's entry;
    then R runs a ``SendSignal`` (``run_core`` on ``default``) whose receiver queries ``other`` and
    opens a block on it. ``scenario``: R's entry was the closed Z right before the send."""
    errors: dict[str, BaseException | None] = {}
    seen: dict[str, Any] = {}
    z_seen: dict[str, Any] = {}
    z_inside, z_may_leave = asyncio.Event(), asyncio.Event()
    r_inside, r_may_send = asyncio.Event(), asyncio.Event()
    context = await _shared_context()
    writer = make_writer(writer_kind)
    returned = asyncio.Event()

    async def caller() -> None:
        try:
            async with pin(OTHER):
                r_inside.set()
                await r_may_send.wait()
                entry = executors._pinned.get().get(OTHER)
                seen["scenario"] = (
                    entry is z_seen.get("block") and entry is not None and entry.closed
                )
                signal = _signal(_receiver_trying((OTHER,), errors))
                seen["send"] = await raised_by(run_core(_sending(signal), ALIAS))
        finally:
            r_inside.set()

    holder = asyncio.create_task(
        record_block(OTHER, z_inside, z_may_leave, z_seen), context=context
    )
    try:
        await z_inside.wait()
        hopping = asyncio.create_task(write_back(writer, returned), context=context)
        await writer.started.wait()
        z_may_leave.set()
        await raised_by(holder)
        sending = asyncio.create_task(caller(), context=context)
        await r_inside.wait()
        writer.release()
        await returned.wait()
    finally:
        z_may_leave.set()
        writer.release()
        r_may_send.set()
    await raised_by(sending)
    await raised_by(hopping)
    return ReceiversOfARepairedSend(seen.get("scenario", False), seen.get("send"), errors)


async def two_aliases_dropped_before_the_send(
    env: CompileEnv, writer_kind: str
) -> ReceiversOfARepairedSend:
    """(ii) A's writer copies the shared Context; the caller R pins ``default`` then ``other``; the
    write-back drops both entries; R runs a ``SendSignal`` whose receiver queries and opens a
    block on both aliases. ``scenario``: neither entry was in R's mapping right before the send.
    (``run_core`` itself looks up ``default`` first, which repairs that one; ``other`` is up to
    the pre-send repair.)"""
    errors: dict[str, BaseException | None] = {}
    seen: dict[str, Any] = {}
    r_inside, r_may_send = asyncio.Event(), asyncio.Event()
    context = await _shared_context()
    writer = make_writer(writer_kind)
    returned = asyncio.Event()

    async def caller() -> None:
        try:
            await writer.started.wait()
            async with pin(ALIAS), pin(OTHER):
                r_inside.set()
                await r_may_send.wait()
                mapping = executors._pinned.get()
                seen["scenario"] = ALIAS not in mapping and OTHER not in mapping
                signal = _signal(_receiver_trying((ALIAS, OTHER), errors))
                seen["send"] = await raised_by(run_core(_sending(signal), ALIAS))
        finally:
            r_inside.set()

    hopping = asyncio.create_task(write_back(writer, returned), context=context)
    sending = asyncio.create_task(caller(), context=context)
    try:
        await r_inside.wait()
        writer.release()
        await returned.wait()
    finally:
        writer.release()
        r_may_send.set()
    await raised_by(sending)
    await raised_by(hopping)
    return ReceiversOfARepairedSend(seen.get("scenario", False), seen.get("send"), errors)


async def sibling_s_pin_dropped_before_the_send(
    env: CompileEnv, writer_kind: str
) -> ReceiversOfARepairedSend:
    """(iii) A's writer copies the shared Context; the sibling S pins ``other``; the write-back
    drops S's entry; then the caller R (same Context, no pin of its own) runs a ``SendSignal``
    whose receiver queries and opens a block on ``other``. ``scenario``: S's entry was not in the
    mapping right before the send."""
    errors: dict[str, BaseException | None] = {}
    seen: dict[str, Any] = {}
    s_inside, s_may_leave = asyncio.Event(), asyncio.Event()
    context = await _shared_context()
    writer = make_writer(writer_kind)
    returned = asyncio.Event()

    async def sibling() -> None:
        try:
            await writer.started.wait()
            async with pin(OTHER):
                s_inside.set()
                await s_may_leave.wait()
        finally:
            s_inside.set()

    async def caller() -> None:
        seen["scenario"] = OTHER not in executors._pinned.get()
        signal = _signal(_receiver_trying((OTHER,), errors))
        seen["send"] = await raised_by(run_core(_sending(signal), ALIAS))

    hopping = asyncio.create_task(write_back(writer, returned), context=context)
    holding = asyncio.create_task(sibling(), context=context)
    try:
        await s_inside.wait()
        writer.release()
        await returned.wait()
        await asyncio.create_task(caller(), context=context)
    finally:
        writer.release()
        s_may_leave.set()
    await raised_by(holding)
    await raised_by(hopping)
    return ReceiversOfARepairedSend(seen.get("scenario", False), seen.get("send"), errors)


@dataclass(frozen=True)
class ClosedElsewhereDuringTheSend:
    z_open_before: bool
    """The sibling's pin Z was open and in the caller's mapping when the send started."""
    send_error: BaseException | None
    z_in_mapping: bool
    """The caller's mapping still holds Z after the send."""
    other_pinned: bool
    query_error: BaseException | None


async def sibling_pin_closed_elsewhere_during_the_send(
    env: CompileEnv,
) -> ClosedElsewhereDuringTheSend:
    """A sibling O (same Context as the caller) opens ``pin("other")`` Z in an async generator and
    ends with it open; the caller runs a ``SendSignal`` whose receiver waits while the generator
    is closed from another task (another Context: Z's exit drops nothing from the shared
    mapping); afterwards the caller looks at ``other`` and queries it."""
    context = await _shared_context()
    kept: list[Any] = []
    seen: dict[str, Any] = {}
    receiver_running, z_closed = asyncio.Event(), asyncio.Event()

    async def opener() -> None:
        generator = _pinning(OTHER)
        kept.append(await anext(generator))
        kept.append(generator)

    async def receiver(**kwargs: Any) -> None:
        receiver_running.set()
        await z_closed.wait()

    async def caller() -> None:
        z = kept[0]
        seen["z_open"] = executors._pinned.get().get(OTHER) is z and not z.closed
        seen["send"] = await raised_by(run_core(_sending(_signal(receiver)), ALIAS))
        seen["z_in_mapping"] = executors._pinned.get().get(OTHER) is z
        seen["pinned"] = current_executor(OTHER).pinned
        seen["query"] = await raised_by(_fetch_other_into([]))

    await asyncio.create_task(opener(), context=context)
    calling = asyncio.create_task(caller(), context=context)
    try:
        await receiver_running.wait()
        await in_gather_child(kept[1].aclose())  # Z's exit runs in another Context
    finally:
        z_closed.set()
    await raised_by(calling)
    return ClosedElsewhereDuringTheSend(
        seen.get("z_open", False),
        seen.get("send"),
        seen.get("z_in_mapping", True),
        seen.get("pinned", True),
        seen.get("query"),
    )


# -- final test review of #93: the pre-send repair of every alias (P2) ----------------------------
@dataclass(frozen=True)
class SnapshotAfterTwoDrops:
    scenario: bool
    """Neither entry was in the caller's mapping right before the snapshot."""
    in_snapshot: tuple[bool, bool]
    """``default`` / ``other`` are in the returned snapshot."""
    in_mapping: tuple[bool, bool]
    """``default`` / ``other`` are in the caller's mapping afterwards."""


async def pinned_snapshot_after_two_drops(
    env: CompileEnv, writer_kind: str
) -> SnapshotAfterTwoDrops:
    """A's writer copies the shared Context; the caller R pins ``default`` then ``other``; the
    write-back drops both entries; R takes ``pinned_snapshot()`` itself (nothing else looks up
    either alias first)."""
    seen: dict[str, Any] = {}
    r_inside, r_may_look = asyncio.Event(), asyncio.Event()
    context = await _shared_context()
    writer = make_writer(writer_kind)
    returned = asyncio.Event()

    async def caller() -> None:
        try:
            await writer.started.wait()
            async with pin(ALIAS), pin(OTHER):
                r_inside.set()
                await r_may_look.wait()
                before = executors._pinned.get()
                seen["scenario"] = ALIAS not in before and OTHER not in before
                snapshot = executors.pinned_snapshot()
                after = executors._pinned.get()
                seen["in_snapshot"] = (ALIAS in snapshot, OTHER in snapshot)
                seen["in_mapping"] = (ALIAS in after, OTHER in after)
        finally:
            r_inside.set()

    hopping = asyncio.create_task(write_back(writer, returned), context=context)
    looking = asyncio.create_task(caller(), context=context)
    try:
        await r_inside.wait()
        writer.release()
        await returned.wait()
    finally:
        writer.release()
        r_may_look.set()
    await raised_by(looking)
    await raised_by(hopping)
    return SnapshotAfterTwoDrops(
        seen.get("scenario", False),
        seen.get("in_snapshot", (False, False)),
        seen.get("in_mapping", (False, False)),
    )


async def sibling_s_two_pins_dropped_before_the_send(
    env: CompileEnv, writer_kind: str
) -> ReceiversOfARepairedSend:
    """A's writer copies the shared Context; the sibling S pins ``default`` then ``other``; the
    write-back drops both entries; the caller R (same Context, no pin of its own) runs a
    ``SendSignal`` on ``default`` whose receiver queries and opens a block on both aliases.
    ``run_core``'s own lookup of ``default`` does not repair a sibling's pin: both are up to the
    pre-send repair. ``scenario``: neither entry was in the mapping right before the send."""
    errors: dict[str, BaseException | None] = {}
    seen: dict[str, Any] = {}
    s_inside, s_may_leave = asyncio.Event(), asyncio.Event()
    context = await _shared_context()
    writer = make_writer(writer_kind)
    returned = asyncio.Event()

    async def sibling() -> None:
        try:
            await writer.started.wait()
            async with pin(ALIAS), pin(OTHER):
                s_inside.set()
                await s_may_leave.wait()
        finally:
            s_inside.set()

    async def caller() -> None:
        mapping = executors._pinned.get()
        seen["scenario"] = ALIAS not in mapping and OTHER not in mapping
        signal = _signal(_receiver_trying((ALIAS, OTHER), errors))
        seen["send"] = await raised_by(run_core(_sending(signal), ALIAS))

    hopping = asyncio.create_task(write_back(writer, returned), context=context)
    holding = asyncio.create_task(sibling(), context=context)
    try:
        await s_inside.wait()
        writer.release()
        await returned.wait()
        await asyncio.create_task(caller(), context=context)
    finally:
        writer.release()
        s_may_leave.set()
    await raised_by(holding)
    await raised_by(hopping)
    return ReceiversOfARepairedSend(seen.get("scenario", False), seen.get("send"), errors)

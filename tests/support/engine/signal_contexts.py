"""``run_core`` of a ``SendSignal`` whose real ``django.dispatch.Signal`` has two async receivers
that open ``async_atomic`` blocks (review M1 of #22). ``Signal.asend`` runs its async receivers
through ``_run_parallel``: ``TaskGroup`` children that share ONE copy of the caller's Context, which
is copied back into the caller's context afterwards. Over the gated recording drivers of
``compile_env`` (aliases ``default`` and ``other``, no database). Every function only observes and
returns an outcome; the tests assert."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from django.dispatch import Signal

from asyncopation.connection.executor import current_executor
from asyncopation.engine.runner import Core, SendSignal, run_core
from asyncopation.transaction import async_atomic
from harness.catalog.models import Book
from tests.support.engine.evaluate import ALIAS, CompileEnv
from tests.support.executors.ops import raised_by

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
    in_flight: int = -1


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
    record.in_flight = env.default.in_flight()
    return record

"""``run_core`` serving the write requests of ADR-0013 Decision 7 (``Execute`` of a ROWCOUNT
statement, ``Atomic``, ``MarkForRollbackOnError``, ``SendSignal``) over the gated recording driver
of ``compile_env`` (no database). Every function only observes and returns an outcome; the tests
assert. Control flow lives here."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast

from django.db import connections
from django.dispatch import Signal

from asyncopation.compile.wrapper import AUTOCOMMIT
from asyncopation.connection import registry
from asyncopation.connection.executor import current_executor
from asyncopation.deletion.delete import delete_core
from asyncopation.engine.compiled import CompiledQuery, ResultKind
from asyncopation.engine.runner import (
    Atomic,
    Compile,
    Core,
    Evaluate,
    Execute,
    MarkForRollbackOnError,
    Returning,
    Scopeless,
    SendSignal,
    run_core,
)
from asyncopation.engine.write import (
    delete_batch_core,
    raw_delete_core,
    update_batch_core,
    update_core,
    update_queryset_core,
)
from asyncopation.testing import ExecResult
from asyncopation.transaction import async_atomic
from harness.catalog.models import Book, Restaurant
from tests.support.connection_entry import has_entry
from tests.support.deletion.deleting import HUB_2_ANSWERS, planned, single_rim_plan
from tests.support.engine.cores import book_query
from tests.support.engine.evaluate import ALIAS, CompileEnv
from tests.support.engine.writes import (
    WriteTrace,
    books_over,
    chunked_answers,
    delete_query,
    drive_scripted,
    no_books,
    no_restaurants,
    pk_rows,
    pks,
    related_update_answers,
    restaurants,
    update_query,
)
from tests.support.executors.ops import in_gather_child, raised_by


def block_state() -> Any:
    """The ``async_atomic`` state of the current (pinned) executor of ``ALIAS``."""
    return cast(Any, current_executor(ALIAS)).transaction


# -- tiny cores ---------------------------------------------------------------------------------
def rowcount_core(query: Any) -> Core[Any]:
    """One ROWCOUNT statement; the answer of its ``Execute`` is returned."""
    compiled = yield Compile(query, ResultKind.ROWCOUNT)
    return (yield Execute(compiled))


def catching_delete() -> Core[str]:
    """``delete_books`` that catches the error of its statement."""
    compiled = yield Compile(delete_query(books_over(ALIAS)), ResultKind.ROWCOUNT)
    try:
        yield Execute(compiled)
    except Exception as exc:
        return f"caught {type(exc).__name__}"
    return "no error"


def delete_books() -> Core[Any]:
    return rowcount_core(delete_query(books_over(ALIAS)))


def delete_nothing() -> Core[Any]:
    return rowcount_core(delete_query(no_books(ALIAS)))


def finalizing_delete(log: list[str], label: str) -> Core[Any]:
    """``delete_books`` with a ``finally`` that records ``label`` when the core ends."""
    try:
        return (yield from delete_books())
    finally:
        log.append(label)


def asking(request: Any) -> Core[Any]:
    """Yields ``request`` and returns its answer."""
    return (yield request)


def asking_with_finally(request: Any, log: list[str], label: str) -> Core[Any]:
    try:
        return (yield request)
    finally:
        log.append(label)


def catching(request: Any, probe: Callable[[], Any]) -> Core[tuple[str, Any]]:
    """Yields ``request``; an ``Exception`` thrown in is caught and named, with what ``probe``
    sees at that moment (in the core's synchronous stretch)."""
    try:
        yield request
    except Exception as exc:
        return type(exc).__name__, probe()
    return "no error", probe()


def viewing() -> Core[tuple[bool, bool]]:
    """What the core sees after a ``Compile``: the executor of ``ALIAS`` pinned, and the
    autocommit flag Django code reads through ``connections[ALIAS]`` (the compile scope's)."""
    yield Compile(book_query(), ResultKind.SINGLE)
    return current_executor(ALIAS).pinned, connections[ALIAS].get_autocommit()


def outer_viewing(request: Any) -> Core[tuple[Any, bool]]:
    """Yields ``request``, then reads the autocommit flag of the outer run."""
    answer = yield request
    return answer, connections[ALIAS].get_autocommit()


def swallowing_marked() -> Core[str]:
    """A nested core that swallows the error of its marked statement and returns (ADR-0011
    Decision 7: the block it runs in is then left marked)."""
    try:
        yield MarkForRollbackOnError(delete_books())
    except ValueError:
        return "swallowed"
    return "no error"


def evaluating() -> Core[Any]:
    """A nested core with a request ``run_core`` refuses (``TypeError`` from ``_require``)."""
    return (yield Evaluate(Book.objects.all()))


# -- outcomes -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Run:
    result: Any = None
    error: BaseException | None = None
    kinds: list[str] = field(default_factory=list)
    """The driver's calls (statements and transaction control), in order."""

    @property
    def error_type(self) -> str | None:
        return None if self.error is None else type(self.error).__name__


async def run(env: CompileEnv, core: Core[Any], *queued: Any) -> Run:
    """``run_core(core, ALIAS)`` with ``queued`` driver results."""
    env.default.queue(*queued)
    try:
        result = await run_core(core, ALIAS)
    except Exception as exc:
        return Run(error=exc, kinds=env.default.kinds())
    return Run(result=result, kinds=env.default.kinds())


async def run_in_block(env: CompileEnv, core: Core[Any], *queued: Any) -> Run:
    """``run`` inside ``async with async_atomic(ALIAS)`` (left normally)."""
    async with async_atomic(ALIAS):
        outcome = await run(env, core, *queued)
    return Run(outcome.result, outcome.error, env.default.kinds())


def needs_rollback_probe() -> Callable[[], bool]:
    """What a catching core records: whether the block is marked when the error reaches it."""
    return lambda: block_state().needs_rollback


def kinds_probe(env: CompileEnv) -> Callable[[], tuple[bool, list[str]]]:
    """What a catching core records: the executor of ``ALIAS`` pinned, and the driver's calls."""
    return lambda: (current_executor(ALIAS).pinned, env.default.kinds())


@dataclass(frozen=True)
class Marked:
    """A run inside an ``async_atomic`` block, and the block's transaction state after it."""

    error: BaseException | None
    needs_rollback: bool
    rollback_exc_is_the_error: bool
    exit_error: str | None
    """The error the block raised when it was left without an exception (ADR-0011 D3)."""
    result: Any = None
    kinds: list[str] = field(default_factory=list)
    """The driver's calls (statements and transaction control), in order."""


async def marked_in_block(env: CompileEnv, core: Core[Any], *queued: Any) -> Marked:
    """Run ``core`` inside a block, read the block's state, leave the block normally."""
    env.default.queue(*queued)
    error: BaseException | None = None
    result: Any = None
    exit_error: str | None = None
    needs_rollback = same = False
    try:
        async with async_atomic(ALIAS):
            try:
                result = await run_core(core, ALIAS)
            except Exception as exc:
                error = exc
            state = block_state()
            needs_rollback = state.needs_rollback
            same = error is not None and state.rollback_exc is error
    except Exception as exc:
        exit_error = type(exc).__name__
    return Marked(error, needs_rollback, same, exit_error, result, env.default.kinds())


async def marked_from_gather_child(env: CompileEnv, core: Core[Any]) -> Marked:
    """Run ``core`` in a ``gather`` child of the task that owns the block."""
    exit_error: str | None = None
    error: BaseException | None = None
    needs_rollback = False
    try:
        async with async_atomic(ALIAS):
            error = await raised_by(in_gather_child(run_core(core, ALIAS)))
            needs_rollback = block_state().needs_rollback
    except Exception as exc:
        exit_error = type(exc).__name__
    return Marked(error, needs_rollback, False, exit_error)


@dataclass(frozen=True)
class CancelledRun:
    cancelled: bool
    log: list[str]
    kinds: list[str]
    in_flight: int


async def atomic_cancelled_in_flight(
    env: CompileEnv, *, in_scopeless: bool = False
) -> CancelledRun:
    """Cancel a run while the statement of its ``Atomic``'s nested core is in flight, or that of the
    scopeless core which the nested one waits for."""
    hold = env.default.hold_statements()
    log: list[str] = []

    class Labelled(list[str]):
        """Each label is recorded with the driver's last call at that moment (close order)."""

        def append(self, label: str) -> None:
            log.append(f"{label} after {env.default.kinds()[-1]}")

    labels = Labelled()
    inner = finalizing_delete(labels, "inner closed")
    if in_scopeless:
        load = asking_with_finally(Evaluate(Book.objects.all()), labels, "load closed")
        inner = asking_with_finally(Scopeless(load), labels, "inner closed")
    outer = asking_with_finally(Atomic(inner), labels, "outer closed")  # referenced: no GC close
    task = asyncio.ensure_future(run_core(outer, ALIAS))
    await hold.wait_entered()
    task.cancel()
    await asyncio.wait([task])
    return CancelledRun(task.cancelled(), list(log), env.default.kinds(), registry.in_flight(ALIAS))


@dataclass(frozen=True)
class CancelledMark:
    run: CancelledRun
    finally_ran: bool
    """The ``finally`` that reads the block's state ran (so ``marked`` was observed, not assumed)."""
    marked: bool | None
    """Whether the cancellation marked the block's state through the mark (``None`` when the
    ``finally`` never ran)."""


async def mark_cancelled_in_flight(env: CompileEnv) -> CancelledMark:
    """Cancel a run inside a block while the statement of its ``MarkForRollbackOnError``'s nested
    core is in flight; also whether the cancellation marked the state through the mark (it must
    not: a ``BaseException`` passes through unmarked)."""
    hold = env.default.hold_statements()
    log: list[str] = []
    seen: list[bool] = []

    async def body() -> None:
        async with async_atomic(ALIAS):
            inner = finalizing_delete(log, "inner closed")
            outer = asking_with_finally(MarkForRollbackOnError(inner), log, "outer closed")
            try:
                await run_core(outer, ALIAS)
            finally:
                state = block_state()
                seen.append(state.rollback_exc is not None)

    task = asyncio.ensure_future(body())
    await hold.wait_entered()
    task.cancel()
    await asyncio.wait([task])
    cancelled = CancelledRun(
        task.cancelled(), list(log), env.default.kinds(), registry.in_flight(ALIAS)
    )
    return CancelledMark(cancelled, len(seen) == 1, seen[0] if len(seen) == 1 else None)


# -- signals ------------------------------------------------------------------------------------
@dataclass
class SignalRun:
    answer: Any = None
    error: BaseException | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)
    """The keyword arguments every receiver was called with."""
    in_scope: list[tuple[bool, bool] | bool] = field(default_factory=list)
    """What a receiver saw of the compile scope: whether a Django connection entry for ``ALIAS``
    existed, and the compile scope's ``AUTOCOMMIT`` ContextVar (``sync_to_async`` copies the
    context into the thread of a sync receiver, so this is what a sync receiver can observe; the
    run is inside a block, so the scope would have set it to ``False``)."""
    receivers: list[Any] = field(default_factory=list)


def _receivers(kind: str, record: SignalRun) -> list[Any]:
    async def async_receiver(**kwargs: Any) -> str:
        record.calls.append(kwargs)
        record.in_scope.append((has_entry(ALIAS), AUTOCOMMIT.get()))
        return "pong"

    def sync_receiver(**kwargs: Any) -> str:
        # Only the ContextVar: `sync_to_async` copies it into asgiref's worker thread, while the
        # thread's connection entries are per thread (and may be left over by earlier tests).
        record.calls.append(kwargs)
        record.in_scope.append(AUTOCOMMIT.get())
        return "pong"

    async def failing_receiver(**kwargs: Any) -> str:
        raise ValueError("receiver failed")

    def failing_sync_receiver(**kwargs: Any) -> str:
        raise ValueError("receiver failed")

    return {
        "none": [],
        "async": [async_receiver],
        "two-async": [async_receiver, async_receiver_too(record)],
        "sync": [sync_receiver],
        "failing": [failing_receiver],
        "failing-sync": [failing_sync_receiver],
    }[kind]


def async_receiver_too(record: SignalRun) -> Any:
    """A second async receiver (a distinct function: a Signal keeps one connection per receiver)."""

    async def another_async_receiver(**kwargs: Any) -> str:
        record.calls.append(kwargs)
        return "pong"

    return another_async_receiver


async def send_signal(
    env: CompileEnv, kind: str, named: dict[str, Any] | None = None, *, catch: bool = False
) -> SignalRun:
    """``run_core`` of a core that yields ``SendSignal(<a fresh Signal>, Book, named)`` with
    receivers of ``kind`` connected (``catch``: the core catches the receiver's error)."""
    record = SignalRun()
    signal = Signal()
    record.receivers = _receivers(kind, record)
    for receiver in record.receivers:
        signal.connect(receiver, weak=False)
    request = SendSignal(signal, Book, dict(named or {}))
    core = catching(request, lambda: None) if catch else asking(request)
    try:
        async with async_atomic(ALIAS):  # a pinned run: its compile scope has autocommit False
            record.answer = await run_core(core, ALIAS)
    except Exception as exc:
        record.error = exc
    return record


@dataclass(frozen=True)
class CancelledSignal:
    cancelled: bool
    log: list[str]
    receiver_cancelled: bool
    in_flight: int


async def signal_cancelled_while_a_receiver_waits(env: CompileEnv) -> CancelledSignal:
    """Cancel a run while the async receiver of a real ``Signal`` waits (in the ``TaskGroup``
    child that ``Signal.asend`` runs it in)."""
    entered = asyncio.Event()
    release = asyncio.Event()
    receiver_log: list[str] = []
    log: list[str] = []

    async def waiting(**kwargs: Any) -> str:
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            receiver_log.append("cancelled")
            raise
        return "pong"

    signal = Signal()
    signal.connect(waiting, weak=False)
    core = asking_with_finally(SendSignal(signal, Book, {}), log, "closed")  # referenced: no GC
    task = asyncio.ensure_future(run_core(core, ALIAS))
    await entered.wait()
    task.cancel()
    await asyncio.wait([task])
    return CancelledSignal(
        task.cancelled(), list(log), receiver_log == ["cancelled"], registry.in_flight(ALIAS)
    )


def receiver_pairs(record: SignalRun) -> list[tuple[Any, str]]:
    """The ``(receiver, response)`` list ``Signal.asend`` answers for ``record``'s receivers."""
    return [(receiver, "pong") for receiver in record.receivers]


def scopeless_books() -> Core[Any]:
    """A scopeless core: the pks of the books, and whether it ever ran inside the compile scope."""
    before = has_entry(ALIAS)
    books = yield Evaluate(Book.objects.all())
    return [book.pk for book in books], before or has_entry(ALIAS)


# -- the write requests, for the refusal of run_scopeless_core -------------------------------------
WRITE_REQUEST_NAMES = {
    "atomic": "Atomic",
    "mark-for-rollback-on-error": "MarkForRollbackOnError",
    "send-signal": "SendSignal",
    "execute-rowcount": "Execute",
    "returning": "Returning",
    "scopeless": "Scopeless",
}


def write_requests() -> dict[str, Any]:
    """One of each write request (``run_scopeless_core`` refuses them all); built per test."""
    compiled = CompiledQuery(
        ALIAS,
        None,
        'DELETE FROM "catalog_book"',
        (),
        ResultKind.ROWCOUNT,
        0,
        False,
        (),
        ResultKind.ROWCOUNT,
    )
    return {
        "atomic": Atomic(delete_books()),
        "mark-for-rollback-on-error": MarkForRollbackOnError(delete_books()),
        "send-signal": SendSignal(Signal(), Book, {}),
        "execute-rowcount": Execute(compiled),
        "returning": Returning(None, ()),
        "scopeless": Scopeless(delete_books()),
    }


# -- drive_scripted against run_core ----------------------------------------------------------
SCRIPTS: dict[str, tuple[Callable[[str], Core[Any]], list[Any]]] = {
    "raw-delete": (lambda alias: raw_delete_core(books_over(alias)), [4]),
    "raw-delete-of-nothing": (lambda alias: raw_delete_core(no_books(alias)), []),
    "delete-batch": (lambda alias: delete_batch_core(Book, pks(150)), [100, 50]),
    "update": (
        lambda alias: update_core(update_query(books_over(alias), {"pages": 5}), alias),
        [7],
    ),
    "update-mti": (
        lambda alias: update_core(update_query(restaurants(alias), {"name": "n"}), alias),
        [pk_rows([1, 3]), 2],
    ),
    "update-mti-of-nothing": (
        lambda alias: update_core(update_query(no_restaurants(alias), {"name": "n"}), alias),
        [],
    ),
    "update-batch-mti": (
        lambda alias: update_batch_core(Restaurant, pks(150), {"name": "n"}, alias),
        chunked_answers(150, related_update_answers),
    ),
    "update-queryset": (
        lambda alias: update_queryset_core(books_over(alias), {"pages": 5}, alias),
        [7],
    ),
    # the branches of drive_scripted that serve nested cores and signals (review m20)
    "atomic": (lambda alias: atomic_raw_delete(alias), [4]),
    "atomic-with-a-savepoint": (lambda alias: atomic_raw_delete(alias, savepoint=True), [4]),
    "marked-delete-batch": (lambda alias: marked_delete_batch(), [100, 50]),
    "send-signal": (lambda alias: signalled_raw_delete(alias), [4]),
    "delete-core-of-a-cascade": (lambda alias: delete_core(planned("hub-2", alias)), HUB_2_ANSWERS),
    "delete-core-of-one-instance": (lambda alias: delete_core(single_rim_plan(alias)), [1]),
}
"""Write cores with the answers their statements get: an int is a ROWCOUNT statement's count, a
list a MULTI statement's rows."""


def atomic_raw_delete(alias: str, *, savepoint: bool = False) -> Core[Any]:
    """``_raw_delete`` inside an ``Atomic`` request (the delete core's block)."""
    return (yield Atomic(raw_delete_core(books_over(alias)), savepoint=savepoint))


def marked_delete_batch() -> Core[Any]:
    """``delete_batch`` of 150 books under ``MarkForRollbackOnError``."""
    return (yield MarkForRollbackOnError(delete_batch_core(Book, pks(150))))


def signalled_raw_delete(alias: str) -> Core[Any]:
    """A ``SendSignal`` of a signal without receivers (``asend`` answers ``[]``), then a delete."""
    responses = yield SendSignal(Signal(), Book, {"instance": None})
    count = yield from raw_delete_core(books_over(alias))
    return responses, count


def driver_results(answers: list[Any]) -> list[Any]:
    """The scripted answers as the recording driver's queued results."""
    return [
        ExecResult(rowcount=answer) if isinstance(answer, int) else answer for answer in answers
    ]


@dataclass(frozen=True)
class Driven:
    result: Any
    executed: list[tuple[str | None, Any]]
    """``(sql, params)`` of every statement, in order."""


@dataclass(frozen=True)
class DrivenTwice:
    scripted: Driven
    run_core: Driven


async def drive_both_ways(env: CompileEnv, name: str) -> DrivenTwice:
    """The case through ``drive_scripted`` and through ``run_core`` over the recording driver
    (the same answers, queued as driver results)."""
    build, answers = SCRIPTS[name]
    trace: WriteTrace = drive_scripted(build(ALIAS), ALIAS, answers)
    env.default.queue(*driver_results(answers))
    result = await run_core(build(ALIAS), ALIAS)
    # BEGIN / COMMIT / SAVEPOINT are the runner's (transaction-control calls carry no SQL);
    # drive_scripted serves an Atomic without them
    executed: list[tuple[str | None, Any]] = [
        (statement.sql, statement.params)
        for statement in env.default.statements
        if statement.sql is not None
    ]
    return DrivenTwice(Driven(trace.result, list(trace.executed)), Driven(result, executed))

"""``async_atomic`` and ``on_commit``: the I/O half of ADR-0011.

``AsyncAtomic`` pins a connection per block (``connection.executor.pin``), drives the sans-I/O
cores of ``transaction.core`` against the pinned executor's transaction-control passthroughs with
``drive`` (the transaction layer's own loop, ADR-0007 Decision 1 amendment: ``transaction`` sits
below ``engine``) and runs the commit hooks after the outermost block returned its connection
(ADR-0011 Decision 10).
"""

# Ported from django/db/transaction.py::atomic, Atomic, mark_for_rollback_on_error @ 6.1.3
# Ported from django/db/backends/base/base.py::BaseDatabaseWrapper.on_commit, BaseDatabaseWrapper.run_and_clear_commit_hooks @ 6.1.3
# Changes: async; `atomic()`'s callable `using` form kept, a non-coroutine function raises
# `TypeError`; each decorated call enters a fresh block; `on_commit` is awaitable and awaits an
# awaitable result; the hooks run after the pin has exited, only when the COMMIT returned; Django's
# manual-transaction branch of `on_commit` (`TransactionManagementError` outside autocommit) is
# dropped: there is no public manual transaction API, a raw `pin()` without a block runs the
# callback now (ADR-0011). `mark_for_rollback_on_error` marks the transaction state of the pinned
# executor, and only for the task that owns the pin (ADR-0013 Decision 7).

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import sys
import weakref
from collections.abc import Awaitable, Callable, Coroutine, Generator
from contextlib import AbstractAsyncContextManager, contextmanager
from dataclasses import dataclass
from types import CodeType, FrameType, TracebackType
from typing import Any, NamedTuple, cast, overload

from django.db import DEFAULT_DB_ALIAS

from asyncopation._django.transaction import TransactionManagementError
from asyncopation.connection import lifecycle
from asyncopation.connection.executor import (
    PinnedExecutor,
    broken_transaction_error,
    current_executor,
    leave_generators,
    pin,
)
from asyncopation.connection.executor import describe_error as _describe
from asyncopation.drivers import passwords
from asyncopation.errors import ConcurrentQueryError
from asyncopation.transaction.core import (
    MARKED_EXIT_MESSAGE,
    AtomicState,
    Block,
    ControlCore,
    ControlRequest,
    ExitResult,
    Hook,
    _Begin,
    _Commit,
    _Rollback,
    _SavepointCreate,
    _SavepointRelease,
    _SavepointRollback,
    check_durable,
    enter_core,
    exit_core,
)

__all__ = ["AsyncAtomic", "async_atomic", "drive", "mark_for_rollback_on_error", "on_commit"]

logger = logging.getLogger("django.db.backends.base")
"""Django's logger name, so existing logging configuration applies (ADR-0011 Decision 10)."""

_RUN_NOW_FAILED = "Error calling %s in on_commit() (%s)."
_HOOK_FAILED = "Error calling %s in on_commit() during transaction (%s)."
_FOREIGN_EXIT = (
    "async_atomic: a block of a shared instance (one entered more than once) cannot be left from "
    "a task that did not enter it, since which of its blocks to leave cannot be known; none is "
    "left here (a block still open is released once the task that opened it is done). Close an "
    "async generator that holds an async_atomic block in the task that iterates it: "
    "`async with contextlib.aclosing(gen()) as rows:`"
)
_NO_OPEN_BLOCK = (
    "async_atomic: this instance has no open block to leave (it was never entered, every block it "
    "opened was already left, or the task that opened it is gone)"
)


# -- the drive loop --------------------------------------------------------------------------
def _marked_exit_error(broken_by: str | None) -> TransactionManagementError:
    """The marked-exit error (ADR-0011 Decision 7). A broken block's has no cause, as Django's
    `closed_in_transaction` exit; what broke the transaction is named in a note (ADR-0001
    Decision 7 (5)). Built here so that no frame of the exit keeps it in a local."""
    error = TransactionManagementError(MARKED_EXIT_MESSAGE)
    if broken_by is not None:
        error.add_note(f"the transaction was broken by {broken_by}")
    return error


async def _close_streams(executor: PinnedExecutor) -> None:
    """Close the streams still open before a statement that ends a block, after the owner check:
    an exit in another task must not close the owner's streams before it is refused."""
    executor.check_owner()
    await executor.close_streams()


async def _serve(request: ControlRequest, executor: PinnedExecutor) -> None:
    """One control request on the pinned executor. The streams still open are closed before the
    statements that end a block (ADR-0011 Decision 3; ADR-0001 Decision 7 amendment); a failure
    there is the failure of the request."""
    if isinstance(request, _SavepointCreate):
        await executor.savepoint(request.sid)
    elif isinstance(request, _SavepointRelease):
        await _close_streams(executor)
        await executor.release_savepoint(request.sid)
    elif isinstance(request, _SavepointRollback):
        await _close_streams(executor)
        await executor.rollback_to_savepoint(request.sid)
    elif isinstance(request, _Commit):
        await _close_streams(executor)
        await executor.commit()
    elif isinstance(request, _Rollback):
        await executor.rollback()  # owner check first; it closes the open streams itself
    else:
        assert isinstance(request, _Begin)
        await executor.begin()


async def drive[T](core: ControlCore[T], executor: PinnedExecutor) -> T:
    """Serve ``core``'s control requests on ``executor`` with ``run_core``'s contract
    (ADR-0011 Decision 3): an ``Exception`` from a request is thrown into the core; a
    ``BaseException`` ends it with ``close()`` (an ``Exception`` from ``close()`` becomes a note on
    the original) and propagates. Open streams are closed before COMMIT, RELEASE SAVEPOINT and
    ROLLBACK TO SAVEPOINT."""
    advance: Callable[[], ControlRequest] = functools.partial(core.send, None)
    try:
        while True:
            try:
                request = advance()
            except StopIteration as stop:
                return stop.value
            try:
                await _serve(request, executor)
            except Exception as exc:
                advance = functools.partial(core.throw, exc)
            else:
                advance = functools.partial(core.send, None)
    except BaseException as original:
        # A cancelled or failed run must not leave the core suspended; an Exception raised while
        # closing never replaces the original (async-correctness rule 4), a BaseException does
        # propagate. A core that returned or raised is finished and closes as a no-op.
        try:
            core.close()
        except Exception as close_error:
            original.add_note(f"closing the core also raised {_describe(close_error)}")
        raise
    finally:
        # `advance` may hold the last error thrown into the core, which may be the one raised
        # here, or one the core handled before it returned or raised another: kept by this
        # frame, which that error's traceback keeps, it would keep the block's frame alive until
        # the cyclic GC runs.
        del advance


# -- the block -------------------------------------------------------------------------------
@dataclass(eq=False, slots=True)
class _Record:
    """One open block: what its exit needs, so it never looks the pin up through the context."""

    pin: AbstractAsyncContextManager[PinnedExecutor]
    executor: PinnedExecutor
    state: AtomicState
    block: Block
    outermost: bool
    caller: tuple[int, CodeType]
    """The frame that entered the block (the ``async with``), as identity and code: its exit is
    matched to this record, not to the task's last one (Decision 5)."""
    holder: tuple[int, CodeType] | None
    """The innermost async generator among the frames that entered the block (directly, or
    through ``AsyncExitStack`` or a helper it awaited), or ``None``: while that generator is
    suspended, no other exit may leave this record (Decision 5)."""


class _Held(NamedTuple):
    """A block entered inside an async generator, until its exit runs (also one without a record)."""

    generator: tuple[int, CodeType]
    executor: PinnedExecutor
    rows: list[tuple[str, int]]
    """Every generator that was around the block, ``PinnedExecutor.entered_generators``."""


Frames = frozenset[tuple[int, CodeType]]


def _suspended(record: _Record, running: Frames) -> bool:
    """The record was entered inside an async generator that is not running now."""
    return record.holder is not None and record.holder not in running


def _entered_by(stack: list[_Record], caller: tuple[int, CodeType], running: Frames) -> int | None:
    """The index of the last record ``caller`` entered, looking down from the top past records of
    suspended async generators only - or anywhere when ``caller`` is an async generator itself (it
    is being closed, possibly inside a later block of the task); ``None`` when there is none."""
    anywhere = bool(caller[1].co_flags & inspect.CO_ASYNC_GENERATOR)
    for index in range(len(stack) - 1, -1, -1):
        if stack[index].caller == caller:
            return index
        if not anywhere and not _suspended(stack[index], running):
            return None
    return None


def _last_not_suspended(stack: list[_Record], running: Frames) -> int:
    """The last fallback of an exit no record matches (``AsyncExitStack``, a helper calling
    ``__aexit__``) and that runs inside no generator holding one: the task's last record not
    entered inside a suspended async generator - such a record above it belongs to a generator
    suspended inside this block, so the exit leaves out of nesting order (Decision 6) instead of
    leaving the generator's block - else the last record."""
    for index in range(len(stack) - 1, -1, -1):
        if not _suspended(stack[index], running):
            return index
    return len(stack) - 1


def _last(held: list[_Held], matches: Callable[[_Held], bool]) -> int | None:
    for index in range(len(held) - 1, -1, -1):
        if matches(held[index]):
            return index
    return None


def _task_root() -> FrameType | None:
    task = asyncio.current_task()
    return getattr(task.get_coro(), "cr_frame", None) if task is not None else None


def _held_by(stack: list[_Record], exiting: tuple[int, CodeType] | None) -> int | None:
    """The index of the task's last record entered inside ``exiting`` - the innermost async
    generator of the exiting side - or ``None``: an exit that matches no record by its frame but
    runs inside a generator leaves that generator's block (through ``AsyncExitStack`` or a helper),
    never a later block of the task (Decision 5)."""
    if exiting is None:
        return None
    for index in range(len(stack) - 1, -1, -1):
        if stack[index].holder == exiting:
            return index
    return None


def _running_frames() -> Frames:
    """The identity and code of every frame of the current task's stack (up to its coroutine)."""
    root = _task_root()
    found: set[tuple[int, CodeType]] = set()
    frame: FrameType | None = sys._getframe(1)
    while frame is not None:
        found.add((id(frame), frame.f_code))
        if frame is root:
            break
        frame = frame.f_back
    return frozenset(found)


def _innermost_generator(depth: int) -> tuple[int, CodeType] | None:
    """The innermost async generator among the frames from ``sys._getframe(depth)`` (relative to
    the caller of this function) up to the task's coroutine, as identity and code: for
    ``__aenter__`` the generator that enters the block, for ``_pop`` the one the exit runs in
    (neither ``__aenter__``, ``__aexit__`` nor ``_pop`` is a generator)."""
    root = _task_root()
    frame: FrameType | None = sys._getframe(depth + 1)
    while frame is not None:
        if frame.f_code.co_flags & inspect.CO_ASYNC_GENERATOR:
            return id(frame), frame.f_code
        if frame is root:
            return None
        frame = frame.f_back
    return None


def _caller_key() -> tuple[int, CodeType]:
    """The identity and code of the frame that called ``__aenter__`` / ``__aexit__`` (never the
    frame itself: a record must not keep it alive)."""
    frame = sys._getframe(2)
    return id(frame), frame.f_code


class AsyncAtomic:
    """An ``async_atomic`` block: an async context manager and a decorator for coroutine functions.

    Holds only its arguments, the records of its open blocks, per task, how often it was entered
    and the pins of blocks entered inside async generators, so one instance may be shared by concurrent tasks and re-entered in one task
    (ADR-0011 Decision 5).
    """

    __slots__ = ("_entries", "_held", "_records", "_watched", "durable", "savepoint", "using")

    def __init__(self, using: str | None, savepoint: bool, durable: bool) -> None:
        self.using = DEFAULT_DB_ALIAS if using is None else using
        self.savepoint = savepoint
        self.durable = durable
        # The tasks are held weakly: an abandoned block's records go with its owner task, and
        # the suspended `pin()` is then finalized by the loop (Decision 5).
        self._records: weakref.WeakKeyDictionary[asyncio.Task[Any], list[_Record]] = (
            weakref.WeakKeyDictionary()
        )
        self._entries = 0
        # The blocks entered inside an async generator, until they are left. Such a generator may be
        # resumed inside its block when the owner task and its records are gone, and is then refused
        # through the pin kept here (ADR-0001 Decision 3, #98).
        self._held: list[_Held] | None = None
        self._watched: weakref.WeakSet[asyncio.Task[Any]] | None = None  # once shared

    # -- records (ADR-0011 Decision 5, amended 2026-11-30) -----------------------------------
    def _push(self, record: _Record, rows: list[tuple[str, int]]) -> None:
        task = asyncio.current_task()
        assert task is not None  # pin() refused to run outside a task
        self._entries += 1
        if self._entries == 2:  # now shared: from here on, a done task's records go
            self._drop_done()
            self._watched = weakref.WeakSet()
            for owner in list(self._records.keys()):
                self._watch(owner)
        stack = self._records.setdefault(task, [])
        if self._watched is not None:
            self._watch(task)
        stack.append(record)
        if record.holder is not None:
            if self._held is None:
                self._held = []
            self._held.append(_Held(record.holder, record.executor, rows))

    def _leave_held(self, record: _Record | None, exiting: tuple[int, CodeType] | None) -> None:
        """The block of ``record`` is left, or, by an exit inside the generator ``exiting`` that found no
        record or was refused, the last block entered inside it, else the last one that was around it
        (entered by a generator it iterates, into an ``AsyncExitStack`` of its own). In the second case
        no exit of ``pin()`` tells the generators around the block that they left it."""
        held = self._held or []
        index: int | None = None
        if record is not None:
            index = _last(
                held,
                lambda entry: (
                    entry.generator == record.holder and entry.executor is record.executor
                ),
            )
        elif exiting is not None:
            index = _last(held, lambda entry: entry.generator == exiting)
            if index is None:
                index = _last(held, lambda entry: (self.using, exiting[0]) in entry.rows)
        if index is not None:
            entry = held.pop(index)
            if record is None:
                leave_generators(entry.rows, entry.executor)

    def _watch(self, task: asyncio.Task[Any]) -> None:
        """Drop ``task``'s records once it is done (a done callback, registered once per task)."""
        assert self._watched is not None
        if task not in self._watched:
            self._watched.add(task)
            task.add_done_callback(self._forget)

    def _forget(self, task: asyncio.Task[Any]) -> None:
        self._records.pop(task, None)

    def _pop(self, caller: tuple[int, CodeType]) -> _Record | None:
        """The record this exit leaves (Decision 5). In the current task: the record the exiting
        frame entered, found from the last one down past records entered inside suspended async
        generators (a generator iterated by this task holds the same instance inside it: that exit
        leaves out of nesting order, Decision 6); else - when no other task's record was entered by
        that frame either - the task's last record entered inside the exiting side's innermost
        async generator, else its last record not entered inside a suspended async generator
        (else its last record). Otherwise the foreign path: an async generator finalized
        elsewhere may leave the only record of an instance entered once; a shared instance refuses
        with ``RuntimeError``. ``None`` when there is no record at all."""
        current = asyncio.current_task()
        stack = self._records.get(current) if current is not None else None
        index: int | None = None
        running: Frames = frozenset()
        if stack:
            if stack[-1].caller == caller:  # the common case: no frame walk
                index = len(stack) - 1
            else:
                running = _running_frames()
                index = _entered_by(stack, caller, running)
        # An async generator's exit never falls back to this task's last record: it is a generator
        # being closed here, whose own record (if any) belongs to another task.
        generator = bool(caller[1].co_flags & inspect.CO_ASYNC_GENERATOR)
        if stack and (
            index is not None
            or (
                not generator
                and not self._entered_elsewhere(caller, current, running)
                and not self._abandoned_here(stack, _innermost_generator(1))
            )
        ):
            owner = current
            if index is None:
                index = _held_by(stack, _innermost_generator(1))
                if index is None:
                    index = _last_not_suspended(stack, running)
        else:
            # The error the foreign path may raise keeps this frame alive through its traceback:
            # it must not hold this task's records (and pins) either.
            current_id = id(current)
            stack = current = None
            found = self._foreign_record(caller, running, current_id)
            if found is None:
                return None
            owner, stack = found
            index = len(stack) - 1
        assert owner is not None
        assert stack is not None
        record = stack.pop(index)
        if not stack:
            del self._records[owner]
        return record

    def _entered_elsewhere(
        self, caller: tuple[int, CodeType], current: asyncio.Task[Any] | None, running: Frames
    ) -> bool:
        """Another task holds a record the exiting frame entered, or one entered inside an async
        generator that is running here: that task's generator is being closed here, inside a
        block of this task (directly, or through an ``AsyncExitStack`` or a helper it awaits), and
        must not leave this task's block."""
        return any(
            record.caller == caller or (record.holder is not None and record.holder in running)
            for task, records in list(self._records.items())
            if task is not current and not task.done()
            for record in records
        )

    def _abandoned_here(self, stack: list[_Record], exiting: tuple[int, CodeType] | None) -> bool:
        """The exit runs inside a generator that entered a block of this instance, or that is around one
        (see ``_leave_held``), and the current task does not own that block: it must not leave a block of
        the current task instead."""
        if exiting is None or _held_by(stack, exiting) is not None:
            return False
        around = (self.using, exiting[0])
        return any(
            around in entry.rows  # `entry.generator` is one of them
            and not any(record.executor is entry.executor for record in stack)
            for entry in self._held or ()
        )

    def _foreign_record(
        self, caller: tuple[int, CodeType], running: Frames, current_id: int
    ) -> tuple[asyncio.Task[Any], list[_Record]] | None:
        if self._entries > 1:
            # The traceback of this error keeps this frame alive: no local may hold an owner
            # task or a record, or its pin would never be released.
            self._drop_done()
            if not running:  # this task has no record: `_pop` skipped the walk
                running = _running_frames()
            self._holders_end_here(caller, running, current_id)
            raise RuntimeError(_FOREIGN_EXIT)
        loop = asyncio.get_running_loop()
        for task, records in list(self._records.items()):
            if records and task.get_loop() is loop:
                return task, records  # entered once: this is the only record there ever was
        return None

    def _holders_end_here(
        self, caller: tuple[int, CodeType], running: Frames, current_id: int
    ) -> None:
        """A refused exit runs in the generator that entered the record (it is being closed
        here): when that generator also holds the record's pin, the pin outlives its holder frame
        and must refuse the owner for good. Only the records of other tasks that the exiting frame
        entered, or that were entered inside a generator running here, are touched: the closing
        task's own records (a generator closing this one) keep their pins."""
        for task, records in list(self._records.items()):
            if id(task) == current_id:
                continue
            for record in records:
                if record.caller == caller or (
                    record.holder is not None and record.holder in running
                ):
                    record.executor.holder_ends_here()

    def _drop_done(self) -> None:
        """Drop the records of tasks that are done: none of them can be left any more, and a
        ``rollback_exc`` traceback may hold the task (``asyncio.timeout``), which would keep its
        weak key - and the pin - alive."""
        for task in [task for task in list(self._records.keys()) if task.done()]:
            del self._records[task]

    # -- enter / exit ----------------------------------------------------------------------
    async def __aenter__(self) -> None:
        manager = pin(self.using)
        executor = await manager.__aenter__()
        rows = executor.entered_generators  # before the next await: a nested block replaces it
        found = executor.transaction
        outermost = found is None
        try:
            if outermost:
                state = AtomicState()
                executor.transaction = state
            else:
                state = cast(AtomicState, found)
                if not state.atomic_blocks:
                    # Inside a raw `pin()`, an outermost exit failed and left its state here,
                    # marked (see `__aexit__`). A BEGIN is not a gated statement, so it is refused
                    # here: it would clear the mark and, on MySQL, commit that block's writes.
                    raise broken_transaction_error() from state.rollback_exc
                check_durable(state, self.durable)
            block = Block(self.savepoint, self.durable)
            await drive(enter_core(state, block, broken=executor.broken), executor)
        except BaseException as error:
            if outermost:
                executor.transaction = None
            if not await manager.__aexit__(type(error), error, error.__traceback__):
                raise
            return  # pragma: no cover - pin() never suppresses an exception
        self._push(
            _Record(
                manager, executor, state, block, outermost, _caller_key(), _innermost_generator(1)
            ),
            rows,
        )

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        record: _Record | None = None
        try:
            record = self._pop(_caller_key())
        finally:
            if self._held:
                self._leave_held(record, None if record else _innermost_generator(1))
        if record is None:
            if exc is not None:
                return  # nothing to leave: the block's exception propagates (Decision 5)
            raise RuntimeError(_NO_OPEN_BLOCK)
        executor, state = record.executor, record.state
        outgoing: BaseException | None = exc
        result: ExitResult | None = None
        exit_failure: BaseException | None = None
        try:
            core = exit_core(state, record.block, exc, broken=executor.broken)
            result = await drive(core, executor)
        except BaseException as failure:
            exit_failure = failure
            if not record.outermost and not isinstance(failure, Exception):
                # The core only saw GeneratorExit; the cause is the cancellation (Decision 9).
                state.mark_for_rollback(failure)
            if exc is not None and isinstance(failure, Exception):
                # The block's own exception wins (async-correctness rule 4).
                exc.add_note(f"leaving the async_atomic block also raised {_describe(failure)}")
            else:
                outgoing = failure
        try:
            if record.outermost:
                if result is not None or state.ended or executor.broken:
                    executor.transaction = None
                    state.rollback_exc = None  # the state is done: it must not keep the error
                elif executor.transaction is not state:
                    # An enclosing raw `pin()` exited first and took the state out of the slot
                    # (ADR-0001 Decision 10b); only the nested blocks still open on it read it
                    # now. It is marked without this exit's error: kept there, that error would
                    # keep this frame alive until the cyclic GC runs.
                    state.mark_for_rollback(None)
                else:
                    # The exit did not end the transaction (a request refused in another task, a
                    # cancelled wait for another task's stream close, or an error that is not the
                    # database's): the state stays, marked, so that the owner's next statement is
                    # refused by the gate instead of running in a transaction without its state.
                    state.mark_for_rollback(exit_failure)
            elif executor.transaction is not state and state.rollback_exc is not exc:
                # The slot no longer holds the state: an enclosing raw `pin()` exited, or the
                # outermost block's exit ran first (out of nesting order, or in another task,
                # refused), and that exit (or its pin exit) dropped it (ADR-0001 Decision 10b).
                # Whatever error is on the state is dropped, unless it is this block's own body
                # exception: the error this exit's core marked it with (the closed pin's
                # `ConcurrentQueryError`, or the `RuntimeError` of an exit out of nesting order),
                # or one an inner block left there. The outermost exit, which would drop it, may
                # already have run, and kept, it would keep this frame alive until the cyclic GC
                # runs. The body's own exception stays: it propagates from here anyway, and
                # ADR-0011 Decision 7 says which marked-exit error it can then be the cause of.
                state.forget_rollback_exc()
            # Taken now: the pin exit forgets `broken_by`.
            broken_by = None if executor.broken_by is None else _describe(executor.broken_by)
            # The pin exit that closes the executor drops a state kept marked here, and its
            # error (ADR-0001 Decision 10b): inside an enclosing raw `pin()`, that pin's exit.
            await self._leave_pin(record, outgoing)
            if outgoing is not None and outgoing is not exc:
                raise outgoing
            if result is not None and result.misordered is not None:
                # Left out of nesting order (Decision 6): raised once the pin has exited, or
                # noted.
                if exc is None:
                    raise result.misordered
                exc.add_note(
                    f"leaving the async_atomic block also raised {_describe(result.misordered)}"
                )
            if exc is not None:
                return
            assert result is not None  # the exit core returned
            if result.marked_exit:
                # D3: raised once the pin has exited (ADR-0011 Decision 7), from the error that
                # marked it.
                raise _marked_exit_error(broken_by) from result.cause
            if record.outermost and state.committed:
                await _run_hooks(state.take_hooks())
        finally:
            # Raised from this frame: a local that keeps the error (`result` through
            # `misordered`) keeps, through its traceback, this frame and the block's alive until
            # the cyclic GC runs. `exc` too, on Python 3.12, once the pin exit raised another
            # error: its traceback then holds the pin generator's frame, and through it this one.
            # `tb` goes with it: it holds the block's frame as `exc`'s traceback does (no listed
            # shape needs it on its own).
            del outgoing, exit_failure, result, exc, tb

    @staticmethod
    async def _leave_pin(record: _Record, outgoing: BaseException | None) -> None:
        """Exit the block's pin with the exception that will propagate (the pin logs its own
        teardown errors then), or normally."""
        try:
            if outgoing is None:
                await record.pin.__aexit__(None, None, None)
            else:
                await record.pin.__aexit__(type(outgoing), outgoing, outgoing.__traceback__)
        finally:
            # On Python 3.12, when the pin exit raises, this frame is in that error's traceback
            # through the pin generator's frame: kept, `outgoing` would keep the block's frame
            # alive until the cyclic GC runs.
            del outgoing

    # -- decorator -------------------------------------------------------------------------
    def __call__[**P, R](
        self, func: Callable[P, Awaitable[R]]
    ) -> Callable[P, Coroutine[Any, Any, R]]:
        """Decorate a coroutine function; anything else raises ``TypeError`` (D4). Each call
        enters a fresh block with the same arguments."""
        if not inspect.iscoroutinefunction(func):
            raise TypeError(
                f"async_atomic decorates coroutine functions (async def); {func!r} is not one"
            )
        using, savepoint, durable = self.using, self.savepoint, self.durable

        @functools.wraps(func)
        async def inner(*args: P.args, **kwargs: P.kwargs) -> R:
            async with AsyncAtomic(using, savepoint, durable):
                return await func(*args, **kwargs)

        return inner


@overload
def async_atomic[**P, R](
    using: Callable[P, Awaitable[R]], savepoint: bool = True, durable: bool = False
) -> Callable[P, Coroutine[Any, Any, R]]: ...
@overload
def async_atomic(
    using: str | None = None, savepoint: bool = True, durable: bool = False
) -> AsyncAtomic: ...
def async_atomic(
    using: str | Callable[..., Awaitable[Any]] | None = None,
    savepoint: bool = True,
    durable: bool = False,
) -> AsyncAtomic | Callable[..., Coroutine[Any, Any, Any]]:
    """``django.db.transaction.atomic`` for async code (ADR-0011 Decision 1).

    ``async with async_atomic():`` or ``@async_atomic`` / ``@async_atomic(using=...)`` on a
    coroutine function. ``using=None`` is ``DEFAULT_DB_ALIAS``.

    Only Asyncopation's calls are part of the block. Django's own ``obj.asave()``, ``obj.adelete()`` and
    ``objects.acreate()`` use Django's connection: inside the block a write there raises
    ``TransactionEscapeError`` and a read warns, unless ``allow_django_connection()`` allows it (ADR-0016)."""
    # Bare decorator: @async_atomic. Decorates a coroutine function (Django: `callable(using)`).
    if callable(using):
        return AsyncAtomic(DEFAULT_DB_ALIAS, savepoint, durable)(
            cast(Callable[..., Awaitable[Any]], using)
        )
    if using is not None and not isinstance(using, str):
        # Not an alias: e.g. a `classmethod` / `staticmethod` object under a bare @async_atomic
        # (not callable itself); refused at decoration, as any non-coroutine function (D4).
        raise TypeError(
            f"async_atomic decorates coroutine functions (async def); {using!r} is not one"
        )
    # Decorator: @async_atomic(...) or context manager: async with async_atomic(...): ...
    return AsyncAtomic(using, savepoint, durable)


# -- commit hooks ----------------------------------------------------------------------------
async def _call(func: Callable[[], Any], robust: bool, message: str) -> None:
    """Call a hook and await an awaitable result; robust: an ``Exception`` from either is logged
    (never a ``CancelledError``, which is a ``BaseException``)."""
    if not robust:
        result = func()
        if inspect.isawaitable(result):
            await result
        return
    try:
        result = func()
        if inspect.isawaitable(result):
            await result
    except Exception as e:
        summary = passwords.password_error_summary(e)
        if summary is None:
            logger.exception(message, getattr(func, "__qualname__", func), e)
        else:
            logger.error(message, getattr(func, "__qualname__", func), summary)


async def _run_hooks(hooks: list[Hook]) -> None:
    """``run_and_clear_commit_hooks``, async: FIFO, one at a time; a non-robust failure or a
    cancellation drops the rest (the list was already swapped out, as in Django)."""
    for _sids, func, robust in hooks:
        await _call(func, robust, _HOOK_FAILED)


async def on_commit(
    func: Callable[[], Any], using: str | None = None, robust: bool = False
) -> None:
    """Run ``func`` after the current ``async_atomic`` transaction of ``using`` commits, or now
    when there is none (ADR-0011 Decision 10). Must be awaited; ``func`` may be sync or return an
    awaitable, which is awaited."""
    if not callable(func):
        raise TypeError("on_commit()'s callback must be a callable.")
    alias = DEFAULT_DB_ALIAS if using is None else using
    lifecycle.require_alias(alias)
    executor = current_executor(alias)
    if isinstance(executor, PinnedExecutor):
        # A child task, or a block that has exited (ADR-0001 Decisions 3 and 5).
        executor.check_owner()
        state = executor.transaction
        if state is not None:
            cast(AtomicState, state).add_hook(func, robust)
            return
    await _call(func, robust, _RUN_NOW_FAILED)


# -- rollback marking (ADR-0013 Decision 7, ADR-0011 Decision 1 amendment) -----------------------
@contextmanager
def mark_for_rollback_on_error(using: str) -> Generator[None]:
    """Django's ``transaction.mark_for_rollback_on_error``: an ``Exception`` leaving the block marks
    the transaction of ``using`` for rollback and propagates.

    The transaction is the ``async_atomic`` state of the current pinned executor (Django's
    ``in_atomic_block``); it is marked (``needs_rollback``, ``rollback_exc``: ADR-0011 Decision 8)
    only when the current task owns the pin, so a ``gather`` child's ``ConcurrentQueryError`` never
    marks its parent's transaction. Outside a block nothing is marked. A ``BaseException``
    (cancellation) passes through unmarked, as in Django. Internal: the engine's
    ``MarkForRollbackOnError`` request uses it; it is not exported from ``asyncopation.transaction``.
    """
    try:
        yield
    except Exception as exc:
        executor = current_executor(using)
        if isinstance(executor, PinnedExecutor) and _owned(executor):
            state = executor.transaction
            if isinstance(state, AtomicState):
                state.mark_for_rollback(exc)
        raise


def _owned(executor: PinnedExecutor) -> bool:
    """Whether the current task may use ``executor`` (its owner and closed checks pass)."""
    try:
        executor.check_owner()
    except ConcurrentQueryError:
        return False
    return True

"""Executors: how a statement reaches a connection (ADR-0001, ADR-0002).

``BorrowedExecutor`` borrows a pooled connection per statement, so concurrent ``gather`` branches
run on different connections. ``PinnedExecutor`` keeps one connection for a whole block (an
``async_atomic`` block, ADR-0011) and belongs to the task that opened it (the owner rule, C2): use from
another task, re-entrant use while a statement or stream is in flight, use after the block
exited and use while the async generator that opened it is suspended (ADR-0001 Decision 3
amendment) raise ``ConcurrentQueryError``. ``current_executor(alias)`` picks one.

Accounting. Every executor gets its driver from ``lifecycle.ensure_driver`` and calls
``registry.statement_started`` right after it returns, with no ``await`` in between
(``statement_started`` does not check for a closing ``close()``, ADR-0004). A pin is one in-flight
unit for its whole lifetime (ADR-0001 Decision 3 amendment), a borrowed statement or stream one for
its own lifetime; ``close(timeout)`` therefore waits for open pins and streams.

Every call to a connection - statements, streams and transaction control - goes through
``_run``: the single place where the ADR-0005 hooks run (``connection.hooks``, #4). An executor
snapshots the subscribers when a call starts (``hooks.active()``, two empty-tuple checks) and, only
when there are any, the time it asked for a pooled connection (``queue_time``).

The owner is a task, so the pinned executor is stored in a contextvar *mapping* (alias -> executor)
that is replaced, never mutated: a child task copies the context, sees the executor and is
rejected by the owner check instead of silently borrowing another connection. No counter lives in
a contextvar (children copy the context). The owner itself finds its open pins in a table keyed
by its task's Context (``_live_pins``) when the mapping misses, and prefers them over another
task's open entry: code that copies a Context and writes the copy back later (Django's
``Signal.asend``, asgiref's ``sync_to_async``) can drop or replace the entry of a coroutine
sharing that Context (ADR-0001 Decision 3, amended for #22).
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
import sys
import weakref
from collections.abc import AsyncGenerator, AsyncIterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from time import perf_counter
from types import CodeType, FrameType, MappingProxyType, TracebackType
from typing import Any, Protocol

from asyncopation._django.transaction import TransactionManagementError
from asyncopation.connection import hooks, registry
from asyncopation.connection.hooks import Subscribers
from asyncopation.connection.lifecycle import ensure_driver
from asyncopation.drivers.base import AsyncDbConnection, AsyncDriver, ExecResult, Params
from asyncopation.errors import ConcurrentQueryError

logger = logging.getLogger("asyncopation.connection")

type Row = tuple[Any, ...]
type Chunks = AbstractAsyncContextManager[AsyncIterator[list[Row]]]

__all__ = [
    "BorrowedExecutor",
    "Executor",
    "PinnedExecutor",
    "TransactionState",
    "current_executor",
    "pin",
    "pinned_snapshot",
    "restore_pinned",
]

OWNER_MESSAGE = (
    "queries inside async_atomic must run in the task that opened it; "
    "move concurrent work outside the transaction"
)
_BUSY_MESSAGE = (
    "a statement or stream is already in flight on this pinned connection; await it (or close the "
    "stream) before running another query"
)
_CLOSED_MESSAGE = (
    "the pinned connection was returned to the pool when its block exited and can no longer be used"
)
_DRIVERS_CLOSED_MESSAGE = (
    "the pinned connection can no longer be used: the drivers were closed by close() while this "
    "block was still open"
)
_REPIN_MESSAGE = (
    "this database is already pinned by another task, which owns the transaction; a block cannot "
    "open an independent one on the same alias in a different task - move concurrent work "
    "outside the transaction"
)
_SUSPENDED_HOLDER_MESSAGE = (
    "this pinned connection belongs to a block opened inside an async generator that is suspended "
    "(left by `async for ... break`, or not resumed yet): it can be used only while that generator "
    "runs. Close the generator before using the database outside it: "
    "`async with contextlib.aclosing(gen()) as rows:`"
)

_BROKEN_MESSAGE = (
    "An error occurred in the current transaction. You can't execute queries until the end of "
    "the 'atomic' block."
)


class TransactionState(Protocol):
    """What a pinned executor reads of the ``async_atomic`` state on its ``transaction`` slot
    (ADR-0001 Decision 10b amendment, ADR-0011 Decision 8). Defined here so ``connection`` never
    imports ``transaction``."""

    @property
    def needs_rollback(self) -> bool: ...

    @property
    def rollback_exc(self) -> BaseException | None: ...


class Executor(Protocol):
    """Runs statements on behalf of one alias; both implementations speak driver-level types."""

    @property
    def alias(self) -> str: ...

    @property
    def pinned(self) -> bool: ...

    async def fetch_all(self, sql: str, params: Params) -> list[Row]: ...

    async def execute(self, sql: str, params: Params) -> ExecResult: ...

    async def execute_many(self, sql: str, batch: Sequence[Params]) -> ExecResult: ...

    def stream(self, sql: str, params: Params, chunk: int) -> Chunks: ...


# -- the choke point -------------------------------------------------------------------------
def _run(
    connection: AsyncDbConnection,
    subscribers: Subscribers,
    alias: str,
    queued_at: float | None,
    kind: str,
    *args: Any,
    outcome: hooks.Outcome | None = None,
) -> Any:
    """The one place every call to a connection passes - statements, streams and transaction
    control. Returns an awaitable, or the context manager of a stream: the driver's own when
    nobody observes (no extra coroutine frame), else the observed form (ADR-0005,
    ``hooks.observed_call``; ``hooks.EVENT_KINDS`` gives the event kind). ``subscribers`` is the
    snapshot taken when the call started; ``queued_at`` is when the executor asked for a pooled
    connection (``None`` on a pinned one); ``outcome`` (pinned, observed calls) records whether
    the call reached the driver and what the driver raised."""
    if not subscribers:
        return getattr(connection, kind)(*args)
    return hooks.observed_call(connection, subscribers, alias, queued_at, kind, args, outcome)


class _Unit:
    """One in-flight unit of the registry, finished exactly once (a stream finalizer or a pin exit
    may race to finish it; the registry clamps a double finish and would hide the bug)."""

    __slots__ = ("alias", "done")

    def __init__(self, alias: str) -> None:
        self.alias = alias
        self.done = False
        registry.statement_started(alias)

    def finish(self) -> None:
        if not self.done:
            self.done = True
            registry.statement_finished(self.alias)


# -- borrowed --------------------------------------------------------------------------------
class BorrowedExecutor:
    """Borrows a pooled connection for each statement (outside a transaction)."""

    __slots__ = ("_alias",)
    pinned = False

    def __init__(self, alias: str) -> None:
        self._alias = alias

    @property
    def alias(self) -> str:
        return self._alias

    async def _statement(self, kind: str, sql: str, params: Any) -> Any:
        alias = self._alias
        driver = await ensure_driver(alias)
        registry.statement_started(alias)  # no await since ensure_driver returned
        try:
            subscribers = hooks.active()
            queued_at = perf_counter() if subscribers else None
            async with driver.connection() as connection:
                return await _run(connection, subscribers, alias, queued_at, kind, sql, params)
        finally:
            registry.statement_finished(alias)

    async def fetch_all(self, sql: str, params: Params) -> list[Row]:
        return await self._statement("fetch_all", sql, params)

    async def execute(self, sql: str, params: Params) -> ExecResult:
        return await self._statement("execute", sql, params)

    async def execute_many(self, sql: str, batch: Sequence[Params]) -> ExecResult:
        return await self._statement("execute_many", sql, batch)

    @asynccontextmanager
    async def stream(
        self, sql: str, params: Params, chunk: int
    ) -> AsyncGenerator[AsyncIterator[list[Row]]]:
        """Holds the connection (and the in-flight count) until the block ends."""
        alias = self._alias
        driver = await ensure_driver(alias)
        registry.statement_started(alias)
        try:
            subscribers = hooks.active()
            queued_at = perf_counter() if subscribers else None
            async with (
                driver.connection() as connection,
                _run(
                    connection, subscribers, alias, queued_at, "stream", sql, params, chunk
                ) as chunks,
            ):
                yield chunks
        finally:
            registry.statement_finished(alias)


# -- pinned ----------------------------------------------------------------------------------
class _PinnedStream:
    """A stream on a pinned connection: exempt from the owner check when closing (async generator
    finalizers run in another task), unusable once closed or once its pin block ended.

    The executor is busy from ``__aenter__`` until the stream is closed, so a stream that is created
    but never entered blocks nothing.
    """

    def __init__(self, executor: PinnedExecutor, sql: str, params: Params, chunk: int) -> None:
        self._executor = executor
        self._statement = (sql, params, chunk)
        self._outcome: hooks.Outcome | None = None  # set when observed
        self._manager: Chunks | None = None
        self._chunks: AsyncIterator[list[Row]] | None = None
        self._finished: asyncio.Future[None] | None = None  # set once a close has begun
        self.closed = False

    async def __aenter__(self) -> _PinnedStream:
        executor = self._executor
        if self.closed or self._manager is not None:
            raise RuntimeError("a stream can be entered only once")
        connection = executor._check()
        executor._busy = True
        try:
            sql, params, chunk = self._statement
            subscribers = hooks.active()  # the finished event goes to the same snapshot
            outcome = self._outcome = hooks.Outcome() if subscribers else None
            manager = _run(
                connection,
                subscribers,
                executor.alias,
                None,
                "stream",
                sql,
                params,
                chunk,
                outcome=outcome,
            )
            self._chunks = await manager.__aenter__()
            self._manager = manager
        except BaseException as exc:
            self.closed = True  # a stream that failed to open is not entered again
            executor._busy = False
            executor._driver_failed(exc, self._outcome)
            raise
        executor._streams.add(self)
        return self

    def __aiter__(self) -> _PinnedStream:
        return self

    async def __anext__(self) -> list[Row]:
        executor = self._executor
        if executor.closed:
            raise ConcurrentQueryError(executor._closed_message)
        if self.closed:
            raise ConcurrentQueryError("the stream was closed and can no longer be read")
        executor.check_owner()
        if self._chunks is None:
            raise RuntimeError("the stream was not entered; use `async with`")
        try:
            return await self._chunks.__anext__()
        except StopAsyncIteration:
            raise
        except BaseException as exc:  # a chunk read: always the driver's (no observer runs here)
            executor._statement_failed(exc)
            raise

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool | None:
        return await self.close(exc_type, exc, tb)

    async def close(
        self,
        exc_type: type[BaseException] | None = None,
        exc: BaseException | None = None,
        tb: TracebackType | None = None,
    ) -> bool | None:
        """Idempotent; never raises on a closed executor and skips the owner check. A second call
        waits for the first one to finish, so the pin never returns its connection while a
        stream is still being closed."""
        if self._finished is not None:
            await asyncio.shield(self._finished)
            return None
        self.closed = True
        if self._manager is None:  # never entered: nothing to close
            self._finished = asyncio.get_running_loop().create_future()
            self._finished.set_result(None)
            return None
        finished = self._finished = asyncio.get_running_loop().create_future()
        executor = self._executor
        executor._streams.discard(self)
        executor._closing.add(self)
        try:
            assert self._manager is not None
            return await self._manager.__aexit__(exc_type, exc, tb)
        except BaseException as failure:
            executor._driver_failed(failure, self._outcome)
            raise
        finally:
            # The body's cancellation, not its errors: it was thrown into the driver's stream,
            # whatever raised it (an observer of another call included).
            if isinstance(exc, asyncio.CancelledError):
                executor._statement_failed(exc)
            executor._closing.discard(self)
            executor._busy = False
            finished.set_result(None)

    async def wait_closed(self) -> None:
        if self._finished is not None:
            await asyncio.shield(self._finished)


class PinnedExecutor:
    """One connection for a whole block, owned by the task that opened it (ADR-0001 C2).

    Created by ``pin``. Transaction control passes straight through to the connection after the
    owner check; the policy (nesting, durable, ``on_commit``, ``needs_rollback``) is
    ``async_atomic``'s (ADR-0011), which this executor only reads through the ``transaction``
    slot for its rollback gate.
    """

    pinned = True

    def __init__(
        self,
        alias: str,
        driver: AsyncDriver,
        connection: AsyncDbConnection,
        owner: asyncio.Task[Any],
    ) -> None:
        self._alias = alias
        self._driver = driver
        self._connection: AsyncDbConnection | None = connection
        self._owner = weakref.ref(owner)
        self._context_key: int | None = None  # its `_live_pins` key, also once the owner is gone
        # The owner task's Context, weakly: compared by identity, never by a reusable id.
        self._context_ref: weakref.ref[contextvars.Context] | None = None
        self._busy = False
        self._in_transaction = False
        self._streams: set[_PinnedStream] = set()  # open streams
        self._closing: set[_PinnedStream] = set()  # streams whose close is under way
        self.closed = False
        self.broken = False
        self.depth = 1
        self._closed_message = _CLOSED_MESSAGE
        self.drivers_closed = False  # close() gave up on this pin (its block is still open)
        self.transaction: TransactionState | None = None  # set by the outermost async_atomic
        # The async generator whose body opened this pin (ADR-0001 Decision 3 amendment): its
        # frame's identity and code, never the frame (that would keep its locals alive).
        self._holder: tuple[int, CodeType] | None = None
        self._holder_gone = False  # the holder frame ended while this pin stays open

    def mark_drivers_closed(self) -> None:
        """``close()`` gave up waiting for this pin and closes the drivers: later use raises."""
        self.closed = True
        self.drivers_closed = True
        self._closed_message = _DRIVERS_CLOSED_MESSAGE

    @property
    def alias(self) -> str:
        return self._alias

    @property
    def block_open(self) -> bool:
        """The block that opened this pin has not exited (``close()`` may have given up on it)."""
        return not self.closed or self.drivers_closed

    # -- checks --------------------------------------------------------------------------
    def _is_owner(self) -> bool:
        try:
            task = asyncio.current_task()
        except RuntimeError:  # no running loop (a thread with a copied Context): no task owns it
            return False
        return task is not None and task is self._owner()

    def _holder_suspended(self) -> bool:
        """The pin was opened inside an async generator that is not running now: its frame is not
        on the current call stack (ADR-0001 Decision 3 amendment)."""
        holder = self._holder
        if holder is None:
            return False
        return self._holder_gone or not _on_stack(holder)

    def holder_ends_here(self) -> None:
        """Called while the holder generator runs its last exit, which leaves this pin open (a
        shared ``async_atomic`` instance refused it, ADR-0011 Decision 5): the frame's identity
        could be reused once it is freed, so the pin refuses every later use for good."""
        if self._holder is not None and _on_stack(self._holder):
            self._holder_gone = True

    def check_owner(self) -> None:
        """The closed and owner checks (not the busy check): ``on_commit`` uses it. A pin opened
        inside an async generator is usable only while that generator runs."""
        if self.closed:
            raise ConcurrentQueryError(self._closed_message)
        if not self._is_owner():
            raise ConcurrentQueryError(OWNER_MESSAGE)
        if self._holder is not None and self._holder_suspended():
            raise ConcurrentQueryError(_SUSPENDED_HOLDER_MESSAGE)

    # Ported from django/db/backends/base/base.py::BaseDatabaseWrapper.validate_no_broken_transaction @ 6.1.3
    # Changes: the gate reads `transaction.needs_rollback` (ADR-0011 Decision 8) and raises `from`
    # `rollback_exc`; it is skipped for BEGIN / COMMIT / ROLLBACK (`gated=False`).
    def _check(self, *, gated: bool = True) -> AsyncDbConnection:
        """Owner, closed and busy checks, then the broken state and - for ``gated`` calls
        (statements, streams, savepoints; not BEGIN / COMMIT / ROLLBACK) - the ``async_atomic``
        rollback gate, Django's ``validate_no_broken_transaction`` (ADR-0001 Decision 10b
        amendment)."""
        self.check_owner()
        if self._busy:
            raise ConcurrentQueryError(_BUSY_MESSAGE)
        if self.broken:
            raise TransactionManagementError(_BROKEN_MESSAGE)
        transaction = self.transaction
        if gated and transaction is not None and transaction.needs_rollback:
            raise TransactionManagementError(_BROKEN_MESSAGE) from transaction.rollback_exc
        assert self._connection is not None
        return self._connection

    def _driver_failed(self, exc: BaseException, outcome: hooks.Outcome | None) -> None:
        """``exc`` left a call: unobserved, it is the driver's own; observed (ADR-0005), only what
        the driver itself raised counts (``outcome.failures``) - an exception an observer or
        interceptor raised never reached the connection and breaks nothing."""
        for failure in (exc,) if outcome is None else outcome.failures:
            self._statement_failed(failure)

    def _statement_failed(self, exc: BaseException) -> None:
        """A cancellation (or a lost connection) inside a transaction ends it: the driver closes
        the connection (driver contract, ADR-0003), so later statements must not run."""
        if self._in_transaction and (
            isinstance(exc, asyncio.CancelledError)
            or (isinstance(exc, Exception) and self._driver.is_disconnect(exc))
        ):
            self.broken = True

    # -- statements ----------------------------------------------------------------------
    async def _statement(self, kind: str, sql: str, params: Any) -> Any:
        connection = self._check()
        self._busy = True
        subscribers = hooks.active()
        outcome = hooks.Outcome() if subscribers else None
        try:
            result = await _run(
                connection, subscribers, self._alias, None, kind, sql, params, outcome=outcome
            )
        except BaseException as exc:
            self._driver_failed(exc, outcome)
            raise
        else:
            if outcome is not None:
                # An interceptor swallowed a driver failure: the connection still saw it.
                for failure in outcome.failures:
                    self._statement_failed(failure)
            return result
        finally:
            self._busy = False

    async def fetch_all(self, sql: str, params: Params) -> list[Row]:
        return await self._statement("fetch_all", sql, params)

    async def execute(self, sql: str, params: Params) -> ExecResult:
        return await self._statement("execute", sql, params)

    async def execute_many(self, sql: str, batch: Sequence[Params]) -> ExecResult:
        return await self._statement("execute_many", sql, batch)

    def stream(self, sql: str, params: Params, chunk: int) -> _PinnedStream:
        """Busy from entering the stream until it is closed: another query meanwhile raises
        (ADR-0001 Decision 7)."""
        self._check()  # fail early; the stream checks again when it is entered
        return _PinnedStream(self, sql, params, chunk)

    # -- transaction control (passthroughs, no policy) ------------------------------------
    async def _control(
        self,
        name: str,
        *args: str,
        begins_transaction: bool = False,
        ends_transaction: bool = False,
        gated: bool = False,
    ) -> None:
        connection = self._check(gated=gated)
        self._busy = True
        previous = self._in_transaction
        if begins_transaction:  # a cancelled BEGIN may have left the connection discarded
            self._in_transaction = True
        subscribers = hooks.active()
        outcome = hooks.Outcome() if subscribers else None
        reached = True
        try:
            await _run(connection, subscribers, self._alias, None, name, *args, outcome=outcome)
        except BaseException as exc:
            reached = outcome is None or outcome.reached  # an observer may stop it before
            self._driver_failed(exc, outcome)
            if begins_transaction and (isinstance(exc, Exception) or not reached):
                self._in_transaction = previous
            raise
        finally:
            self._busy = False
            if ends_transaction and reached:  # even a failed COMMIT / ROLLBACK ended it
                self._in_transaction = False

    async def begin(self) -> None:
        await self._control("begin", begins_transaction=True)

    async def commit(self) -> None:
        await self._control("commit", ends_transaction=True)

    async def rollback(self) -> None:
        """No-op on a broken transaction (the connection is already discarded): cleanup code must
        not replace the error that broke it."""
        self.check_owner()
        try:
            if not self.broken:
                await self.close_streams()  # a stream still open must not skip the ROLLBACK
        finally:
            if self.broken:  # already broken, or breaking while its streams were closed
                self._in_transaction = False
            else:
                await self._control("rollback", ends_transaction=True)

    async def savepoint(self, sid: str) -> None:
        await self._control("savepoint", sid, gated=True)

    async def release_savepoint(self, sid: str) -> None:
        await self._control("release_savepoint", sid, gated=True)

    async def rollback_to_savepoint(self, sid: str) -> None:
        await self._control("rollback_to_savepoint", sid, gated=True)

    # -- teardown ------------------------------------------------------------------------
    async def close_streams(self) -> None:
        """Close every open stream and wait for closes under way; the first error is raised after
        all of them were tried."""
        failures: list[BaseException] = []
        for stream in [*self._streams, *self._closing]:
            try:
                await stream.close()
                await stream.wait_closed()
            except BaseException as exc:
                failures.append(exc)
        if failures:  # a cancellation must not be hidden behind an ordinary error
            raise next((f for f in failures if isinstance(f, asyncio.CancelledError)), failures[0])

    async def _invalidate(self) -> None:
        """The block exited: refuse further use and close the streams still open."""
        # The executor's own state first: none of it raises, while `unregister_pin` needs a running
        # loop (an exit run with none must still leave a closed executor behind).
        _untrack(self)
        self.closed = True
        self.drivers_closed = False  # the block is over: the owner may borrow again
        registry.unregister_pin(self._alias, self)  # close() must not flag a block that ended
        try:
            await self.close_streams()
        finally:
            self._connection = None


# -- pin and selection -----------------------------------------------------------------------
_pinned: contextvars.ContextVar[Mapping[str, PinnedExecutor]] = contextvars.ContextVar(
    "asyncopation_pinned", default=MappingProxyType({})
)
_borrowed: dict[str, BorrowedExecutor] = {}

_live_pins: dict[int, dict[str, weakref.ref[PinnedExecutor]]] = {}
"""``id(Context of the owner task)`` -> alias -> weak reference to the open pin of that alias held
by a task running in that Context (ADR-0001 Decision 3, amended for #22). Tasks that share one
Context - the async receivers of one ``Signal.asend`` - share one entry, and at most one of them
holds an open pin of an alias (the same-alias refusal). How the owner finds its own pin, and how
``pin()`` and ``restore_pinned`` find a sibling's, when a Context write-back dropped or replaced a
mapping entry. Nothing is referenced strongly (ADR-0011 Decision 5): a reused id is told apart by
the executor's weak owner reference (its task must run in that Context), a collected executor
removes its entry, a block's exit removes it wherever the exit runs, and an empty Context entry
is deleted, so ``if _live_pins`` is false again once no pin is open."""


def _track(executor: PinnedExecutor, task: asyncio.Task[Any]) -> None:
    context = task.get_context()
    key = executor._context_key = id(context)
    executor._context_ref = weakref.ref(context)
    alias = executor.alias

    def collected(ref: weakref.ref[PinnedExecutor]) -> None:
        _drop_ref(key, alias, ref)

    pins = _live_pins.setdefault(key, {})
    pins[alias] = weakref.ref(executor, collected)
    # Bound again after the store: a collection between `setdefault` and the store, in this
    # thread, may have run another row's callback, which deletes an emptied per-Context dict (it
    # never raises). With event loops in several threads a callback may still run after the
    # re-bind; that only orphans this row (a later lookup misses it), never raises.
    _live_pins[key] = pins


def _drop_ref(key: int, alias: str, ref: weakref.ref[PinnedExecutor]) -> None:
    pins = _live_pins.get(key)
    if pins is not None and pins.get(alias) is ref:
        del pins[alias]
        if not pins:
            _live_pins.pop(key, None)  # a weakref callback may run at any point: never raise


def _untrack(executor: PinnedExecutor) -> None:
    key = executor._context_key
    if key is None:  # never tracked (refused before)
        return
    pins = _live_pins.get(key)
    ref = pins.get(executor.alias) if pins is not None else None
    if ref is not None and ref() is executor:
        _drop_ref(key, executor.alias, ref)


def _context_pin(alias: str) -> tuple[asyncio.Task[Any] | None, PinnedExecutor | None]:
    """The current task and the open pin of ``alias`` held by a task of the current task's
    Context (that task itself or one sharing its Context), whatever the mapping says."""
    try:
        task = asyncio.current_task()
    except RuntimeError:  # no running loop: no task owns anything here
        return None, None
    if task is None:
        return None, None
    context = task.get_context()
    pins = _live_pins.get(id(context))
    ref = pins.get(alias) if pins is not None else None
    executor = ref() if ref is not None else None
    if executor is None or not executor.block_open:
        return task, None
    owner = executor._owner()
    if owner is None or owner.get_context() is not context:  # a reused id
        return task, None
    return task, executor


def _own_pin(alias: str) -> PinnedExecutor | None:
    """The current task's own pin of ``alias`` whose block is open, whatever the mapping says."""
    task, executor = _context_pin(alias)
    return executor if executor is not None and executor._owner() is task else None


def _repair(alias: str, executor: PinnedExecutor) -> None:
    """Put the owner's open pin back into the current mapping (a write-back dropped or replaced
    it), so that tasks the owner creates from now on inherit it again."""
    current = _pinned.get()
    if current.get(alias) is not executor:
        _pinned.set(MappingProxyType({**current, alias: executor}))


def _sibling_pin(alias: str) -> bool:
    """Another task sharing the current task's Context has an open pin of ``alias`` (two async
    receivers of one ``Signal.asend``), even when a write-back dropped its mapping entry."""
    task, executor = _context_pin(alias)
    return executor is not None and executor._owner() is not task


@asynccontextmanager
async def pin(alias: str) -> AsyncGenerator[PinnedExecutor]:
    """Pin one connection of ``alias`` to the current task for the block (``async_atomic``,
    ADR-0011). The owner pinning the same alias again reuses the executor; another task
    doing so raises ``ConcurrentQueryError``; another alias is independent."""
    existing = _own_pin(alias) if _live_pins else None
    if existing is None:
        existing = _pinned.get().get(alias)
        if (existing is None or existing.closed) and _live_pins and _sibling_pin(alias):
            # A task sharing this Context holds an open pin of the alias that a write-back erased
            # from the mapping: refused before the pool checkout, as a visible one is.
            raise ConcurrentQueryError(_REPIN_MESSAGE)
    if existing is not None and existing.drivers_closed and existing._is_owner():
        raise ConcurrentQueryError(_DRIVERS_CLOSED_MESSAGE)  # no new block inside a lost one
    if existing is not None and not existing.closed:
        if not existing._is_owner():
            raise ConcurrentQueryError(_REPIN_MESSAGE)
        if existing._holder is not None and existing._holder_suspended():
            raise ConcurrentQueryError(_SUSPENDED_HOLDER_MESSAGE)
        _repair(alias, existing)
        existing.depth += 1
        try:
            yield existing
        finally:
            existing.depth -= 1
        return
    if asyncio.current_task() is None:  # pragma: no cover - a coroutine always runs in a task
        raise RuntimeError("pin() needs a running asyncio task")
    driver = await ensure_driver(alias)
    unit = _Unit(alias)  # no await since ensure_driver returned
    try:
        async with driver.connection() as connection:
            # Re-checked after the awaits above: a coroutine sharing this Context (Django's
            # `Signal.asend` runs every async receiver of one send in one Context) may have pinned
            # the alias meanwhile; its live block is another task's, as for a block found on entry
            # (the connection goes back to the pool on the way out). `_live_pins` (keyed by the task's
            # Context) is asked too: a write-back may have dropped that sibling's entry.
            raced = _pinned.get().get(alias)
            if (raced is not None and not raced.closed) or (_live_pins and _sibling_pin(alias)):
                raise ConcurrentQueryError(_REPIN_MESSAGE)
            # The owner is looked up here, not kept in a local: this suspended frame must not hold
            # the task strongly (async_atomic keeps its blocks per task, weakly - ADR-0011 Decision 5).
            executor = PinnedExecutor(alias, driver, connection, _current_task())
            executor._holder = _holding_generator()
            registry.register_pin(alias, executor)
            # No await since the re-check: a refused pin is never tracked.
            _track(executor, _current_task())
            if registry.pins_closed(asyncio.get_running_loop()):  # close() passed while we waited
                executor.mark_drivers_closed()
            # The mapping current now, not the one read before the awaits above: coroutines that
            # share one Context (Django's `Signal.asend` runs every async receiver of one send in
            # one Context) would otherwise drop a sibling's entry or revive a closed pin
            # (ADR-0001 Decision 3, amended for #22).
            _pinned.set(MappingProxyType({**_pinned.get(), alias: executor}))
            try:
                try:
                    yield executor
                except BaseException:
                    try:
                        await executor._invalidate()
                    except Exception as failure:  # the block's own error wins
                        logger.error("asyncopation: closing a pinned block failed: %r", failure)
                    raise
                await executor._invalidate()
            finally:
                _forget_pin(alias, executor)
    finally:
        unit.finish()


async def _driven_by_async_with() -> AsyncGenerator[None]:  # pragma: no cover - never iterated
    yield


_ASYNC_WITH_DRIVER = type(asynccontextmanager(_driven_by_async_with)())
_ASYNC_WITH_CODES = frozenset(
    {_ASYNC_WITH_DRIVER.__aenter__.__code__, _ASYNC_WITH_DRIVER.__aexit__.__code__}
)
"""``contextlib.asynccontextmanager`` resumes its generator from these: an ``async with`` resumes
it again, so its suspension inside the body is not an abandonment (``pin`` itself is one)."""


def _task_root() -> FrameType | None:
    """The frame of the current task's coroutine: a frame walk stops there. Below it run the loop
    or, for an eager task (``asyncio.eager_task_factory``) started inside an async generator, the
    frames of the code that created the task - not callers of this task's code."""
    task = asyncio.current_task()
    return getattr(task.get_coro(), "cr_frame", None) if task is not None else None


def _on_stack(holder: tuple[int, CodeType]) -> bool:
    root = _task_root()
    frame: FrameType | None = sys._getframe(2)
    while frame is not None:
        if id(frame) == holder[0] and frame.f_code is holder[1]:
            return True
        if frame is root:
            return False
        frame = frame.f_back
    return False


def _holding_generator() -> tuple[int, CodeType] | None:
    """The innermost async generator among the callers whose body opens this pin, skipping those
    driven by ``asynccontextmanager``: while it is suspended, its pin must not serve the task that
    iterates it (``async for ... break`` leaves the pin in that task's context; ADR-0001 Decision 3
    amendment, ADR-0011 Decision 5)."""
    root = _task_root()
    frame: FrameType | None = sys._getframe(1)
    while frame is not None:
        if frame.f_code.co_flags & inspect.CO_ASYNC_GENERATOR:
            caller = frame.f_back
            if caller is None or caller.f_code not in _ASYNC_WITH_CODES:
                return id(frame), frame.f_code
        if frame is root:
            return None
        frame = frame.f_back
    return None


def _current_task() -> asyncio.Task[Any]:
    task = asyncio.current_task()
    assert task is not None  # checked when the pin started
    return task


def _forget_pin(alias: str, executor: PinnedExecutor) -> None:
    """Remove this executor from the *current* context's mapping, leaving other entries alone.

    No token is reset: the block may exit in another Context than it entered (an async generator
    finalized by another task), and restoring a copy taken at entry would also revive or drop the
    entries of other pins.
    """
    # The mapping and the table first: neither raises, while `unregister_pin` needs a running loop.
    _untrack(executor)
    current = _pinned.get()
    if current.get(alias) is executor:
        _pinned.set(MappingProxyType({k: v for k, v in current.items() if k != alias}))
    registry.unregister_pin(alias, executor)


def current_executor(alias: str) -> Executor:
    """The pinned executor of ``alias`` in this context, else the alias's borrowed executor.

    A *closed* pinned executor is returned as is, so that a child task which copied the context
    gets an error instead of silently borrowing another connection (ADR-0001 Decision 5); only
    the owner task itself, whose own block ended in a context it does not share (a finalizer ran
    the exit elsewhere), falls back to a borrowed connection - never while the block is still open
    because ``close()`` gave up on it: its owner must get the error, not run outside the
    transaction. When the mapping has no open pin of ``alias``, the open pin held by a task of the
    current task's Context is returned (``_live_pins``): the owner's own, put back into the
    mapping, or a sibling's, whose owner check refuses - a Context write-back cannot make either
    borrow (ADR-0001 Decision 3, amended for #22).
    """
    found = _pinned.get().get(alias)
    if found is not None and (not found.closed or found.drivers_closed):
        if not found._is_owner():
            # Another task's open block; a write-back may have put it over the current task's
            # own open pin, which wins (as in pin()). Otherwise its use is refused.
            own = _own_pin(alias) if _live_pins else None
            if own is not None:
                _repair(alias, own)
                return own
        return found
    if _live_pins:
        task, held = _context_pin(alias)
        if held is not None:  # a write-back dropped the entry of a pin of this Context
            if held._owner() is task:
                _repair(alias, held)  # the owner's own: put it back
            return held  # a sibling's (another task of this Context): its owner check refuses
    if found is not None and not (found.closed and found._is_owner()):
        return found
    borrowed = _borrowed.get(alias)
    if borrowed is None:
        borrowed = _borrowed[alias] = BorrowedExecutor(alias)
    return borrowed


def pinned_snapshot() -> Mapping[str, tuple[PinnedExecutor, bool]]:
    """Before code that copies the Context (``Signal.asend``): put the open pins of the current
    task's Context that a write-back dropped back into the mapping, so the copy carries them (a
    receiver then sees the caller's block and is refused, instead of borrowing or opening its own
    transaction; ``run_core`` keeps its executor, so a core never heals the mapping itself); then
    the mapping with whether each block was open, for :func:`restore_pinned`."""
    if _live_pins:
        _repair_context_pins()
    return {alias: (executor, executor.block_open) for alias, executor in _pinned.get().items()}


def _repair_context_pins() -> None:
    """Put every open pin of the current task's Context that the mapping lacks back into it (one
    table lookup; a pin already in the mapping costs one identity test)."""
    try:
        task = asyncio.current_task()
    except RuntimeError:  # pragma: no cover - a send runs in a task
        return
    if task is None:  # pragma: no cover - a send runs in a task
        return
    context = task.get_context()
    pins = _live_pins.get(id(context))
    if not pins:
        return
    current = _pinned.get()
    for alias, ref in list(pins.items()):
        executor = ref()
        if executor is None or current.get(alias) is executor or not executor.block_open:
            continue
        owner = executor._owner()
        if owner is not None and owner.get_context() is context:  # not a reused id
            _repair(alias, executor)
            current = _pinned.get()


def restore_pinned(snapshot: Mapping[str, tuple[PinnedExecutor, bool]]) -> None:
    """After code that copies the Context and writes it back (``Signal.asend``) returned, set each
    alias of the current mapping, of the snapshot and of this Context's open pins to, in order:
    the current entry if its block is open; else the snapshot's if its block is still open; else
    the open pin a task of this Context holds (one the write-back erased: a task sharing the
    caller's Context pinned during the send); else the snapshot's entry if it was already closed
    then or belongs to another Context (a pin inherited from a parent, which must keep raising,
    ADR-0001 Decision 5); else nothing (a pin of this Context closed during the send, which the
    write-back put back). Merged, not overwritten: the caller's Context
    may be shared with tasks that pinned or closed meanwhile (ADR-0013 Decision 10)."""
    current = _pinned.get()
    task = asyncio.current_task()
    context = task.get_context() if task is not None else None
    kept: dict[str, PinnedExecutor] = {}
    for alias in dict.fromkeys([*current, *snapshot, *_context_aliases()]):
        found = current.get(alias)
        before = snapshot.get(alias)
        if found is not None and found.block_open:
            kept[alias] = found
        elif before is not None and before[0].block_open:
            kept[alias] = before[0]
        elif (held := _context_pin(alias)[1]) is not None:
            kept[alias] = held
        elif before is not None and (
            not before[1]
            or before[0]._context_ref is None
            or before[0]._context_ref() is not context
        ):
            # Closed before the send, or opened in another Context and inherited (ADR-0001
            # Decision 5: its later use must still raise); only a pin of this Context that closed
            # during the send can have been put back by the write-back.
            kept[alias] = before[0]
    if kept != dict(current):
        _pinned.set(MappingProxyType(kept))


def _context_aliases() -> list[str]:
    try:
        task = asyncio.current_task()
    except RuntimeError:  # pragma: no cover - restore_pinned runs in a task
        return []
    pins = _live_pins.get(id(task.get_context())) if task is not None else None
    return list(pins) if pins is not None else []

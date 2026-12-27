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
snapshots the subscribers when a call starts (``hooks.active()``, two empty-tuple checks and an empty-dict check) and, only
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
    "block_open",
    "current_executor",
    "describe_error",
    "leave_generators",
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
_RETIRED_MESSAGE = "the test that opened this async_atomic block has ended, and rolled it back; its connection is gone"
_DRIVERS_CLOSED_MESSAGE = (
    "the pinned connection can no longer be used: the drivers were closed by close() while this "
    "block was still open"
)
_REPIN_MESSAGE = (
    "this database is already pinned by another task, which owns the transaction; a block cannot "
    "open an independent one on the same alias in a different task - move concurrent work "
    "outside the transaction"
)
_GENERATOR_STEP_MESSAGE = (
    "this step of an async generator runs inside a block that another task opened in an earlier step; "
    "the block belongs to that task (and is rolled back once it is gone). Run every step of the "
    "generator, its close included, in one task"
)
_SUSPENDED_HOLDER_MESSAGE = (
    "this pinned connection belongs to a block opened inside an async generator that is suspended "
    "(left by `async for ... break`, or not resumed yet): it can be used only while that generator "
    "runs. Close the generator before using the database outside it: "
    "`async with contextlib.aclosing(gen()) as rows:`"
)

# How long a cancelled block waits for a stream close under way in another task (an async-generator
# finalizer) on a driver whose ROLLBACK can discard a connection with open streams, before it ends
# the transaction that way (ADR-0001 Decision 7 (2)). Tests patch it.
STREAM_CLOSE_WAIT = 5.0
_STREAM_CLOSE_WAIT_MESSAGE = (
    "a stream close in another task did not finish within {seconds:g} s while the task was being "
    "cancelled; the transaction was rolled back"
)

_BROKEN_MESSAGE = (
    "An error occurred in the current transaction. You can't execute queries until the end of "
    "the 'atomic' block."
)


def broken_transaction_error() -> TransactionManagementError:
    """What the rollback gate raises (``raise ... from`` what broke or marked the transaction)."""
    return TransactionManagementError(_BROKEN_MESSAGE)


def describe_error(error: BaseException) -> str:
    """``repr(error)`` for a note; a failing ``__repr__`` must not replace the original."""
    try:
        return repr(error)
    except Exception:
        return f"{type(error).__name__} (its repr failed)"


class TransactionState(Protocol):
    """What a pinned executor reads of the ``async_atomic`` state on its ``transaction`` slot
    (ADR-0001 Decision 10b amendment, ADR-0011 Decision 8). Defined here so ``connection`` never
    imports ``transaction``."""

    @property
    def needs_rollback(self) -> bool: ...

    @property
    def rollback_exc(self) -> BaseException | None: ...

    def forget_rollback_exc(self) -> None:
        """Drop ``rollback_exc`` and keep the mark (``needs_rollback``). The pin exit calls it on
        a state still in the slot: nothing reaches the gate any more, so the error's traceback
        must not keep the block's frames alive (ADR-0011 Decision 7). A nested ``savepoint=False``
        block still open on that pin then raises its marked-exit error without the cause.
        Synchronous, no I/O, never raises (ADR-0001 Decision 10b)."""
        ...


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

    __slots__ = ("alias", "done", "flight")

    def __init__(self, alias: str) -> None:
        self.alias = alias
        self.done = False
        self.flight = registry.statement_started(alias)

    def finish(self) -> None:
        if not self.done:
            self.done = True
            registry.statement_finished(self.alias, self.flight)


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
        flight = registry.statement_started(alias)  # no await since ensure_driver returned
        try:
            subscribers = hooks.active()
            queued_at = perf_counter() if subscribers else None
            async with driver.connection() as connection:
                return await _run(connection, subscribers, alias, queued_at, kind, sql, params)
        finally:
            registry.statement_finished(alias, flight)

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
        flight = registry.statement_started(alias)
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
            registry.statement_finished(alias, flight)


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
        if self.closed and not executor.closed:
            raise ConcurrentQueryError("the stream was closed and can no longer be read")
        executor.check_owner()  # the closed check too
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
        waits for the first one to finish, so the pin exit waits for a close under way; when that
        wait is cancelled the driver drops a connection a close still reads (ADR-0003 Decision 5
        (e)), so it never goes back to the pool in use."""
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
            if failure is not exc and isinstance(failure, Exception):
                if exc is not None and not isinstance(exc, GeneratorExit):
                    # The body's exception wins over a failing close (async-correctness rule 4;
                    # ADR-0001 Decision 7 (5)), whatever it is (a `CancelledError`,
                    # `KeyboardInterrupt` or `SystemExit` too): the close error becomes a note on
                    # it (maintainer decision of 2026-12-06).
                    exc.add_note(f"closing the stream also raised {describe_error(failure)}")
                    # As `contextlib` does when the thrown exception itself comes back: thrown
                    # into the driver's stream, it picked up that generator's frames, and those
                    # frames kept the caller's - an `async_atomic` block's - alive (on Python
                    # 3.12) until the cyclic GC runs.
                    exc.__traceback__ = tb
                    return None
                if isinstance(exc, GeneratorExit) and (
                    _cancelling() or (executor.broken and not executor._is_owner())
                ):
                    # `aclose()` of a generator holding the stream, run while a cancellation is
                    # in flight (`contextlib.aclosing`), or by another task (the loop's finalizer,
                    # which nobody awaits) once the transaction is broken: the failure is
                    # recorded above (the broken-state error is raised from it) and logged, and
                    # the generator closes (Decision 7 (5)). A failure that broke nothing still
                    # propagates out of another task's `aclose()`.
                    logger.debug(
                        "asyncopation: closing a stream from aclose() failed: %s",
                        describe_error(failure),
                    )
                    return None
            raise
        finally:
            # The body's cancellation, not its errors: it was thrown into the driver's stream,
            # whatever raised it (an observer of another call included).
            if isinstance(exc, asyncio.CancelledError):
                executor._statement_failed(exc)
            executor._closing.discard(self)
            # Defensive: while the busy check refuses a second stream this equals False.
            executor._busy = bool(executor._streams or executor._closing)
            finished.set_result(None)

    async def wait_closed(self) -> None:
        if self._finished is not None:
            await asyncio.shield(self._finished)


class PinnedExecutor:
    """One connection for a whole block, owned by the task that opened it (ADR-0001 C2).

    Created by ``pin``. Transaction control passes straight through to the connection after the
    owner check; the policy (nesting, durable, ``on_commit``, ``needs_rollback``) is
    ``async_atomic``'s (ADR-0011), which this executor reads through the ``transaction`` slot for
    its rollback gate; its pin exit only empties the slot and makes the state forget its error
    (``forget_rollback_exc()``).
    """

    pinned = True

    def __init__(
        self,
        alias: str,
        driver: AsyncDriver,
        connection: AsyncDbConnection,
        owner: asyncio.Task[Any],
        *,
        drops_streams: bool = False,
    ) -> None:
        self._alias = alias
        self._driver = driver
        self._connection: AsyncDbConnection | None = connection
        # The driver's ROLLBACK discards a connection with open streams (ADR-0001 Decision 7);
        # read by pin() before the acquire, while the driver is certainly open.
        self._drops_streams = drops_streams
        self._owner = weakref.ref(owner)
        self._loop = weakref.ref(owner.get_loop())
        self._context_key: int | None = None  # its `_live_pins` key, also once the owner is gone
        # The owner task's Context, weakly: compared by identity, never by a reusable id.
        self._context_ref: weakref.ref[contextvars.Context] | None = None
        self._busy = False
        self._in_transaction = False
        self._streams: set[_PinnedStream] = set()  # open streams
        self._closing: set[_PinnedStream] = set()  # streams whose close is under way
        self.closed = False
        self.broken = False
        self.broken_by: BaseException | None = None  # the failure that broke the transaction
        self.depth = 1
        self._closed_message = _CLOSED_MESSAGE
        self.drivers_closed = False  # close() gave up on this pin (its block is still open)
        self.retired = False
        self.transaction: TransactionState | None = None  # set by the outermost async_atomic
        # The async generator whose body opened this pin (ADR-0001 Decision 3 amendment): its
        # frame's identity and code, never the frame (that would keep its locals alive).
        self._holder: tuple[int, CodeType] | None = None
        self._holder_gone = False  # the holder frame ended while this pin stays open
        # The generators around the block entered last: `AsyncAtomic` reads them right after it entered
        # `pin()`, for an exit that no longer finds the block's record.
        self.entered_generators: list[tuple[str, int]] = []

    def mark_drivers_closed(self) -> None:
        """``close()`` gave up waiting for this pin and closes the drivers: later use raises."""
        # This order: `block_open`, read from another thread (ADR-0016), must not be false in between.
        self.drivers_closed = True
        self.closed = True
        self._closed_message = _DRIVERS_CLOSED_MESSAGE

    def retire(self) -> None:
        """``rolled_back()`` has ended over the open block (ADR-0025). What is still in it, and what began in it, is
        refused: it would commit. See ``forget_retired()`` for the rest of the task."""
        self.closed = self.retired = True
        self._closed_message = _RETIRED_MESSAGE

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
        owned = self._is_owner()
        is_foreign = not owned and not self.retired
        if is_foreign and _generator_pins and _foreign_generator_pin(self.alias) is self:
            raise ConcurrentQueryError(_GENERATOR_STEP_MESSAGE)
        if self.closed:
            raise ConcurrentQueryError(self._closed_message)
        if not owned:
            raise ConcurrentQueryError(OWNER_MESSAGE)
        if self._holder is not None and self._holder_suspended():
            raise ConcurrentQueryError(_SUSPENDED_HOLDER_MESSAGE)

    # Ported from django/db/backends/base/base.py::BaseDatabaseWrapper.validate_no_broken_transaction @ 6.1.3
    # Changes: the gate reads `transaction.needs_rollback` (ADR-0011 Decision 8) and raises `from`
    # `rollback_exc`; it is skipped for BEGIN / COMMIT / ROLLBACK (`gated=False`).
    def _check(self, *, gated: bool = True, allow_busy: bool = False) -> AsyncDbConnection:
        """The closed, owner and suspended-holder checks, the broken state (raised from what broke
        it), the busy check, then - for ``gated`` calls
        (statements, streams, savepoints; not BEGIN / COMMIT / ROLLBACK) - the ``async_atomic``
        rollback gate, Django's ``validate_no_broken_transaction`` (ADR-0001 Decision 10b
        amendments). A broken executor's connection is gone, so a stream close still running in
        another task (busy) must not hide the broken-transaction error (Decision 7 (2))."""
        self.check_owner()
        if self.broken:
            raise broken_transaction_error() from self.broken_by
        if self._busy and not allow_busy:
            raise ConcurrentQueryError(_BUSY_MESSAGE)
        transaction = self.transaction
        if gated and transaction is not None and transaction.needs_rollback:
            raise broken_transaction_error() from transaction.rollback_exc
        assert self._connection is not None
        return self._connection

    def _driver_failed(self, exc: BaseException | None, outcome: hooks.Outcome | None) -> None:
        """``exc`` left a call (``None``: the call returned): unobserved, it is the driver's own;
        observed (ADR-0005), only what the driver itself raised counts (``outcome.failures``) - an
        exception an observer or interceptor raised never reached the connection and breaks
        nothing, and a failure an interceptor swallowed or retried still does."""
        if outcome is None:
            if exc is not None:
                self._statement_failed(exc)
            return
        for failure in outcome.failures:
            self._statement_failed(failure)
        # Read: the frames that hold `outcome` are in these errors' tracebacks, and kept they
        # would keep the caller's frames alive until the cyclic GC runs.
        outcome.failures.clear()

    def _statement_failed(self, exc: BaseException) -> None:
        """A cancellation (or a lost connection) inside a transaction ends it: the driver closes
        the connection (driver contract, ADR-0003), so later statements must not run."""
        if self._in_transaction and (
            isinstance(exc, asyncio.CancelledError)
            or (isinstance(exc, Exception) and self._driver.is_disconnect(exc))
        ):
            self._break(exc)

    def _break(self, cause: BaseException | None) -> None:
        """Mark the transaction broken, keeping the first failure that broke it (the broken-state
        error is raised from it, ADR-0001 Decision 7 (5))."""
        if not self.broken:
            self.broken_by = cause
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
                # An interceptor swallowed or retried a driver failure: the connection still saw it.
                self._driver_failed(None, outcome)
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
        allow_busy: bool = False,
    ) -> None:
        connection = self._check(gated=gated, allow_busy=allow_busy)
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
        not replace the error that broke it. On a driver whose ROLLBACK discards a connection with
        open streams, the ROLLBACK is passed at once and the streams are closed after it
        (ADR-0001 Decision 7 (1))."""
        self.check_owner()
        if not self.broken and self._drops_streams and (self._streams or self._closing):
            await self._rollback_dropping_streams()
            return
        propagating: BaseException | None = None
        try:
            if not self.broken:
                await self.close_streams()  # a stream still open must not skip the ROLLBACK
        except asyncio.CancelledError as cancelled:
            propagating = cancelled
            raise
        finally:
            try:
                if self.broken:  # already broken, or breaking while its streams were closed
                    self._in_transaction = False
                else:
                    try:
                        await self._control("rollback", ends_transaction=True)
                    except Exception as error:
                        if propagating is None:
                            raise
                        _note(propagating, "the ROLLBACK", error)  # the cancellation keeps going
            finally:
                # Its traceback holds this frame: kept, it would keep the caller's frames alive
                # until the cyclic GC runs.
                propagating = None

    async def _rollback_dropping_streams(self) -> None:
        """ADR-0001 Decision 7 (1): the ROLLBACK is passed at once, without waiting for a stream
        close under way in another task (the driver ends the transaction without reading or
        writing, and that close then ends at once), and the streams of this task are closed after
        it."""
        propagating: BaseException | None = None
        try:
            await self._pass_rollback()
        except BaseException as error:
            propagating = error
            raise
        finally:
            try:
                await self._close_streams_of(list(self._streams))
            except Exception as failure:
                if propagating is None:
                    raise
                _note(propagating, "closing the streams", failure)  # rule 4: the first error wins
            finally:
                propagating = None  # as in rollback(): its traceback holds this frame

    async def _pass_rollback(self) -> None:
        """The ROLLBACK passthrough that may run while streams are open (Decision 10b)."""
        try:
            await self._control("rollback", ends_transaction=True, allow_busy=True)
        finally:
            self._busy = bool(self._streams or self._closing)

    def _guarded_wait(self) -> bool:
        """A wait for another task's stream close that may end the transaction (Decision 7 (2)):
        on a driver whose ROLLBACK discards, while the executor is open, not broken and in a
        transaction."""
        return self._drops_streams and not self.closed and not self.broken and self._in_transaction

    async def _wait_closing(self, limit: float | None) -> bool:
        """Wait for the stream closes under way in other tasks; ``False`` when ``limit`` ran out
        first."""
        pending = list(self._closing)
        try:
            async with asyncio.timeout(limit):
                for stream in pending:
                    await stream.wait_closed()
        except TimeoutError:
            return False
        return True

    async def _end_by_passthrough(self, propagating: BaseException) -> None:
        """End the transaction with the discarding ROLLBACK passthrough and break the executor,
        ``propagating`` (the cancellation, or the error about to be raised) becoming its cause
        unless something broke it first; a failing passthrough is a note on ``propagating``."""
        try:
            if not (self.broken or self.closed):  # else nothing can be passed
                await self._pass_rollback()
        except Exception as error:
            _note(propagating, "the ROLLBACK", error)
        finally:
            self._break(propagating)
            self._in_transaction = False

    async def savepoint(self, sid: str) -> None:
        await self._control("savepoint", sid, gated=True)

    async def release_savepoint(self, sid: str) -> None:
        await self._control("release_savepoint", sid, gated=True)

    async def rollback_to_savepoint(self, sid: str) -> None:
        await self._control("rollback_to_savepoint", sid, gated=True)

    # -- teardown ------------------------------------------------------------------------
    async def close_streams(self) -> None:
        """Close every open stream and wait for closes under way; the first error is raised after
        all of them were tried. On a driver whose ROLLBACK discards a connection with open streams,
        a close under way in another task is awaited inside a transaction with a guard (ADR-0001
        Decision 7 (2)): for at most ``STREAM_CLOSE_WAIT`` while the owner is being cancelled,
        past which the transaction is ended that way, the executor is broken and
        ``TransactionManagementError`` is raised; a cancellation during the wait ends it the same
        way at once and keeps propagating."""
        if self._closing and self._guarded_wait():
            limit = STREAM_CLOSE_WAIT if _cancelling() else None
            try:
                waited = await self._wait_closing(limit)
            except asyncio.CancelledError as cancelled:
                await self._end_by_passthrough(cancelled)
                raise
            if not waited:
                gave_up = TransactionManagementError(
                    _STREAM_CLOSE_WAIT_MESSAGE.format(seconds=STREAM_CLOSE_WAIT)
                )
                try:
                    await self._end_by_passthrough(gave_up)  # the documented error wins
                    raise gave_up
                finally:
                    del gave_up  # raised from this frame: no local may tie the two together
        await self._close_streams_of([*self._streams, *self._closing])

    @staticmethod
    async def _close_streams_of(streams: list[_PinnedStream]) -> None:
        failures: list[BaseException] = []
        for stream in streams:
            try:
                await stream.close()
                await stream.wait_closed()
            except BaseException as exc:
                failures.append(exc)
        if failures:  # a cancellation must not be hidden behind an ordinary error
            try:
                raise next(
                    (f for f in failures if isinstance(f, asyncio.CancelledError)), failures[0]
                )
            finally:
                del failures  # raised from this frame: the list must not keep the error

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
            self.broken_by = None  # its traceback must not keep the block's frames alive
            # A state left marked in the slot (an `async_atomic` exit that did not end the
            # transaction, inside this pin) guarded the owner's next statement while the pin was
            # open; nothing reaches the gate any more, so it must not keep its error either.
            kept, self.transaction = self.transaction, None
            if kept is not None:
                kept.forget_rollback_exc()


def _note(error: BaseException, what: str, failure: BaseException) -> None:
    error.add_note(f"{what} also raised {describe_error(failure)}")


def _cancelling() -> bool:
    """The current task is being cancelled (a cancellation is in flight or was swallowed)."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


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


class _GeneratorRow:
    """The blocks of one pin that one async generator is inside of."""

    __slots__ = ("blocks", "code", "key", "pin")

    def __init__(self, key: tuple[str, int], code: CodeType, executor: PinnedExecutor) -> None:
        def collected(ref: weakref.ref[PinnedExecutor]) -> None:
            row = _generator_pins.get(key)
            if row is not None and row.pin is ref:
                _generator_pins.pop(key, None)  # may run at any point: never raise

        self.key = key
        self.code = code
        self.pin = weakref.ref(executor, collected)
        self.blocks = 0

    def leave(self) -> None:
        self.blocks -= 1
        if self.blocks <= 0 and _generator_pins.get(self.key) is self:
            del _generator_pins[self.key]


_generator_pins: dict[tuple[str, int], _GeneratorRow] = {}
"""``(alias, id(frame))`` of every async generator that is inside a block -> its row, whose code and pin
tell a reused id apart (ADR-0001 Decision 3, amended for #98). A generator's steps may run in different
tasks: the body, resumed inside the block by a task that does not own the pin, finds the pin here and
is refused, instead of borrowing a connection outside the transaction. The row stays while the body is
inside the block, also once the owner task is gone and the loop rolled the transaction back. Neither
the frame (its locals) nor the pin is referenced strongly: the ``pin()`` manager in the generator's
frame keeps the pin, or the ``AsyncAtomic`` instance there (``AsyncAtomic._held``), so the row goes with
the frame when the generator is freed without running its exit."""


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
    Context (that task itself or one sharing its Context), whatever the mapping says. A retired one
    counts: its block is not over, and what is still in it must not borrow."""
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
    if executor is None or not (executor.block_open or executor.retired):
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


def _sibling_pin(alias: str) -> PinnedExecutor | None:
    """The open pin of ``alias`` of another task sharing the current task's Context (two async
    receivers of one ``Signal.asend``), even when a write-back dropped its mapping entry."""
    task, executor = _context_pin(alias)
    return executor if executor is not None and executor._owner() is not task else None


def _record_generators(alias: str, executor: PinnedExecutor) -> list[tuple[str, int]]:
    """Count one more block of ``executor`` for every async generator among the callers of ``pin()``
    (the frame that calls this), up to the task's coroutine; returns their keys, for
    ``_forget_generators``."""
    root = _task_root()
    keys: list[tuple[str, int]] = []
    frame: FrameType | None = sys._getframe(1).f_back
    while frame is not None:
        if frame.f_code.co_flags & inspect.CO_ASYNC_GENERATOR:
            key = (alias, id(frame))
            row = _generator_pins.get(key)
            if row is None or row.code is not frame.f_code or row.pin() is not executor:
                row = _generator_pins[key] = _GeneratorRow(key, frame.f_code, executor)
            row.blocks += 1
            keys.append(key)
        if frame is root:
            break
        frame = frame.f_back
    return keys


def _forget_generators(keys: list[tuple[str, int]], executor: PinnedExecutor) -> None:
    """The exit of ``pin()`` (the frame that calls this): its generators left the block, unless the
    loop finalizes a pin whose owner task is gone. Their bodies are then still inside the block."""
    caller = sys._getframe(1).f_back
    if caller is not None and caller.f_code in _ASYNC_WITH_CODES:
        leave_generators(keys, executor)


def leave_generators(keys: Sequence[tuple[str, int]], executor: PinnedExecutor) -> None:
    """A block of ``executor`` that was opened inside the generators ``keys`` (its
    ``entered_generators``) is left."""
    for key in keys:
        row = _generator_pins.get(key)
        if row is not None and row.pin() is executor:
            row.leave()


def _foreign_generator_pin(alias: str) -> PinnedExecutor | None:
    """The pin of ``alias`` around the innermost async generator on the stack that is inside a block, when
    another task owns it (closed once that task is gone): that task ran the step that opened the block,
    the current task runs a later one. Also when the test that opened the block has ended (``retire()``)."""
    try:
        root = _task_root()
    except RuntimeError:  # no running loop: no generator of a task runs here
        return None
    frame: FrameType | None = sys._getframe(2)
    while frame is not None:
        if frame.f_code.co_flags & inspect.CO_ASYNC_GENERATOR:
            row = _generator_pins.get((alias, id(frame)))
            if row is not None and row.code is frame.f_code:
                executor = row.pin()
                if executor is not None:
                    is_usable = executor._is_owner() and not executor.retired
                    return None if is_usable else executor
        if frame is root:
            return None
        frame = frame.f_back
    return None


@asynccontextmanager
async def pin(alias: str) -> AsyncGenerator[PinnedExecutor]:
    """Pin one connection of ``alias`` to the current task for the block (``async_atomic``,
    ADR-0011). The owner pinning the same alias again reuses the executor; another task
    doing so raises ``ConcurrentQueryError``; another alias is independent."""
    if _generator_pins and (foreign := _foreign_generator_pin(alias)) is not None:
        raise ConcurrentQueryError(_RETIRED_MESSAGE if foreign.retired else _GENERATOR_STEP_MESSAGE)
    existing = _own_pin(alias) if _live_pins else None
    if existing is None:
        existing = _pinned.get().get(alias)
        if (existing is None or existing.closed) and _live_pins:
            sibling = _sibling_pin(alias)
            if sibling is not None:
                # A task sharing this Context holds an open pin of the alias that a write-back erased
                # from the mapping: refused before the pool checkout, as a visible one is.
                raise ConcurrentQueryError(_RETIRED_MESSAGE if sibling.retired else _REPIN_MESSAGE)
    if existing is not None and existing.retired:
        if existing._is_owner():
            _repair(alias, existing)
        raise ConcurrentQueryError(_RETIRED_MESSAGE)
    if existing is not None and existing.drivers_closed and existing._is_owner():
        raise ConcurrentQueryError(_DRIVERS_CLOSED_MESSAGE)  # no new block inside a lost one
    if existing is not None and not existing.closed:
        if not existing._is_owner():
            raise ConcurrentQueryError(_REPIN_MESSAGE)
        if existing._holder is not None and existing._holder_suspended():
            raise ConcurrentQueryError(_SUSPENDED_HOLDER_MESSAGE)
        _repair(alias, existing)
        existing.depth += 1
        generators = existing.entered_generators = _record_generators(alias, existing)
        try:
            yield existing
        finally:
            _forget_generators(generators, existing)
            existing.depth -= 1
        return
    if asyncio.current_task() is None:  # pragma: no cover - a coroutine always runs in a task
        raise RuntimeError("pin() needs a running asyncio task")
    driver = await ensure_driver(alias)
    # Read while the driver is open (close() may close it while this pin waits in the pool) and
    # before the unit starts, so a failing read cannot leave the unit open.
    drops_streams = driver.capabilities.rollback_discards_open_streams
    unit = _Unit(alias)  # no await since ensure_driver returned
    try:
        async with driver.connection() as connection:
            # Re-checked after the awaits above: a coroutine sharing this Context (Django's
            # `Signal.asend` runs every async receiver of one send in one Context) may have pinned
            # the alias meanwhile; its live block is another task's, as for a block found on entry
            # (the connection goes back to the pool on the way out). `_live_pins` (keyed by the task's
            # Context) is asked too: a write-back may have dropped that sibling's entry.
            raced = _pinned.get().get(alias)
            if (raced is not None and not raced.closed) or (
                _live_pins and _sibling_pin(alias) is not None
            ):
                raise ConcurrentQueryError(_REPIN_MESSAGE)
            # The owner is looked up here, not kept in a local: this suspended frame must not hold
            # the task strongly (async_atomic keeps its blocks per task, weakly - ADR-0011 Decision 5).
            executor = PinnedExecutor(
                alias, driver, connection, _current_task(), drops_streams=drops_streams
            )
            executor._holder = _holding_generator()
            registry.register_pin(alias, executor)
            # No await since the re-check: a refused pin is never tracked.
            _track(executor, _current_task())
            if registry.pins_closed(
                alias, asyncio.get_running_loop()
            ):  # close() passed while we waited
                executor.mark_drivers_closed()
            # The mapping current now, not the one read before the awaits above: coroutines that
            # share one Context (Django's `Signal.asend` runs every async receiver of one send in
            # one Context) would otherwise drop a sibling's entry or revive a closed pin
            # (ADR-0001 Decision 3, amended for #22).
            _pinned.set(MappingProxyType({**_pinned.get(), alias: executor}))
            generators = executor.entered_generators = _record_generators(alias, executor)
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
                _forget_generators(generators, executor)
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


def forget_retired(alias: str) -> None:
    """``rolled_back()`` is entered or left in this Context: a block of ``alias`` that an ended test left open there no
    longer counts, unless the caller is still in it. A suspended generator holds it, whose steps are refused by
    themselves, or its task is gone."""
    # A write-back may have dropped it from the mapping, or put it over a later one.
    for found in (_pinned.get().get(alias), _context_pin(alias)[1]):
        if found is None or not found.retired:
            continue
        owner = found._owner()
        current = _pinned.get()
        if found._holder_suspended() or owner is None or owner.done():
            _untrack(found)
            if current.get(alias) is found:
                _pinned.set(MappingProxyType({k: v for k, v in current.items() if k != alias}))
        else:
            _repair(alias, found)  # for the tasks that start in the block from now on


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
    borrow (ADR-0001 Decision 3, amended for #22). Before all that: inside an async generator whose
    block another task opened, that task's pin is returned, whose owner check refuses (#98).
    """
    if _generator_pins:
        foreign = _foreign_generator_pin(alias)
        if foreign is not None:
            return foreign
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
    if found is not None and (found.retired or not (found.closed and found._is_owner())):
        return found
    borrowed = _borrowed.get(alias)
    if borrowed is None:
        borrowed = _borrowed[alias] = BorrowedExecutor(alias)
    return borrowed


def block_open(alias: str) -> bool:
    """Whether the code that asks was started inside a block of ``alias`` that is still open, in whatever task
    or thread it runs (a copied Context has the pin). For the check on Django's connections (ADR-0016): one read
    of the mapping, so a pin that a Context write-back dropped is not found."""
    found = _pinned.get().get(alias)
    if found is None or not found.block_open:
        return False
    loop = found._loop()  # a loop that was closed over an open block ended it: no exit will run
    return loop is not None and not loop.is_closed()


def pinned_snapshot() -> Mapping[str, tuple[PinnedExecutor, bool]]:
    """Before code that copies the Context (``Signal.asend``): put the open pins of the current
    task's Context that a write-back dropped back into the mapping, so the copy carries them (a
    receiver then sees the caller's block and is refused, instead of borrowing or opening its own
    transaction; ``run_core`` keeps its executor, so a core never heals the mapping itself); then
    the mapping with whether each block was open, for :func:`restore_pinned`. Dropped ``observe()`` /
    ``intercept()`` registrations are put back too, so the receivers report to them (ADR-0005
    Decision 6)."""
    hooks.active()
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
        if executor is None or current.get(alias) is executor:
            continue
        if not (executor.block_open or executor.retired):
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

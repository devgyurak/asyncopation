"""The driver that ``rolled_back()`` puts in front of a pool (ADR-0025).

It holds one connection with an open transaction and lends it to one borrower at a time. What a borrower does to its
transaction happens to a savepoint, so the layers above work as in production: an outermost ``async_atomic`` begins,
commits and rolls back here. The savepoints of this driver are called ``asyncopation_t<n>``; those of ``async_atomic``
(``s_x<n>``) pass through.
"""

from __future__ import annotations

import asyncio
import contextvars
import itertools
import weakref
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from django.db import InterfaceError

from asyncopation.connection.executor import describe_error
from asyncopation.drivers.base import (
    AsyncDbConnection,
    AsyncDriver,
    Capabilities,
    ExecResult,
    Params,
    PoolStats,
)

type Row = tuple[Any, ...]

DEFAULT_TIMEOUT = 5.0
ROLLBACK_LIMIT = 30.0
"""Seconds for a rollback at the end of a test, and for a cancelled statement to end. A server that does not answer must not stop the runner; the connection is
then closed."""
_START = "asyncopation_t0"
_NEWEST = "asyncopation_t"
_IMMEDIATE = "SET CONSTRAINTS ALL IMMEDIATE"
_DEFERRED = "SET CONSTRAINTS ALL DEFERRED"
_RETURNED = "the connection was returned to rolled_back() and can no longer be used"


@dataclass(frozen=True)
class Traits:
    """What a transaction of a database does that this driver has to make up for."""

    checks_at_commit: bool = False
    """It has deferred constraints, which a savepoint would never check."""
    failure_spoils: bool = False
    """After a failed statement the transaction takes no other one."""
    array_leaves_rows: bool = False
    """A failed ``execute_many()`` leaves the rows before the error."""
    may_end_silently: bool = False
    """A failed statement may have ended the transaction, and the session goes on in a new one."""


TRAITS = {
    "django.db.backends.postgresql": Traits(checks_at_commit=True, failure_spoils=True),
    "django.db.backends.mysql": Traits(may_end_silently=True),
    "django.db.backends.oracle": Traits(checks_at_commit=True, array_leaves_rows=True),
}


class TransactionLost(RuntimeError):
    """The transaction of the test is gone, and with it what the test wrote. No ``DatabaseError``: code that tries
    again after one must not swallow it."""


class _Turns:
    """Who has the connection. The others wait in the order of asking."""

    def __init__(self, timeout: float | None) -> None:
        self.timeout = timeout
        self.idle = asyncio.Event()  # nobody has it
        self.idle.set()
        self.in_block = False
        self.closed = False
        self.holder_name = ""
        self._holder: weakref.ref[asyncio.Task[Any]] | None = None
        self._times = 0  # how often the holder borrowed it
        self._waiting: deque[tuple[asyncio.Future[None], asyncio.Task[Any]]] = deque()
        self._since = 0.0  # when it changed hands

    @property
    def holder(self) -> asyncio.Task[Any] | None:
        """The task that has it (``None`` too when that task is gone and left it behind)."""
        return None if self._holder is None else self._holder()

    def names(self) -> list[str]:
        """The tasks that have it or wait for it."""
        held = [] if self.idle.is_set() else [self.holder_name]
        return [*held, *(named(task) for _, task in self._waiting)]

    async def take(self) -> None:
        task = asyncio.current_task()
        assert task is not None
        if self.closed:
            raise RuntimeError(
                "a query started while rolled_back() was ending: await every task before the test ends"
            )
        if self._times and self.holder is task and not self.in_block:
            self._times += 1  # an interceptor runs a query of its own
            return
        if self.idle.is_set():
            self._give_to(task)
            return
        loop = asyncio.get_running_loop()
        turn = (loop.create_future(), task)
        future = turn[0]
        self._waiting.append(turn)
        try:
            while not future.done():
                left = None if self.timeout is None else self._since + self.timeout - loop.time()
                if left is not None and left <= 0:
                    raise RuntimeError(self._stuck())
                await asyncio.wait({future}, timeout=left)
            future.result()
        except BaseException:
            if future.done() and not future.cancelled() and future.exception() is None:
                self.give()  # cancelled when it had just been handed over
            elif turn in self._waiting:
                self._waiting.remove(turn)
            raise

    def _stuck(self) -> str:
        where = "inside an async_atomic block" if self.in_block else "for a statement"
        return (
            f"rolled_back() has one connection, and {self.holder_name} has held it {where} for more than"
            f" {self.timeout:g} s. Usually a block waits for a task that needs the connection too. If a statement takes"
            " that long, use rolled_back(timeout=...) or RollbackTestCase.rollback_timeout; code that needs two connections is tested with TransactionTestCase"
        )

    def _give_to(self, task: asyncio.Task[Any]) -> None:
        self._holder, self.holder_name = weakref.ref(task), named(task)
        self._times = 1
        self._since = asyncio.get_running_loop().time()
        self.idle.clear()

    def give(self) -> None:
        self._times -= 1
        if self._times > 0:
            return
        self._holder, self._times, self.in_block = None, 0, False
        while self._waiting:
            future, task = self._waiting.popleft()
            if not future.done():
                self._give_to(task)
                future.set_result(None)
                return
        self.idle.set()

    def close(self) -> None:
        """Refuse new borrowers and those that wait."""
        self.closed = True
        waiting, self._waiting = self._waiting, deque()
        for future, _task in waiting:
            if not future.done():
                future.set_exception(
                    RuntimeError(
                        "rolled_back() ended while this query waited for the connection: await every task before the"
                        " test ends"
                    )
                )


class RollbackDriver:
    """An ``AsyncDriver`` whose connections are all the one that holds the transaction of the test."""

    def __init__(
        self, alias: str, real: AsyncDriver, traits: Traits, timeout: float | None
    ) -> None:
        self.alias = alias
        self.real = real
        self.traits = traits
        self.turns = _Turns(timeout)
        self.lost_by: BaseException | None = None
        self.rows_may_stay = False  # something committed, or the server rolled everything back
        self._numbers = itertools.count(1)
        self._manager: AbstractAsyncContextManager[AsyncDbConnection] | None = None
        self._raw: AsyncDbConnection | None = None
        self._leases: set[_Lease] = set()  # not given back yet
        self._quiet = asyncio.Event()  # no unit runs
        self._quiet.set()
        self._go_on = asyncio.Event()  # not set between pause() and resume()
        self._go_on.set()
        self._ending = False  # test_ended() was called
        self.helpers: set[asyncio.Task[Any]] = set()  # which run the units

    # -- the contract of a driver ----------------------------------------------------------
    @property
    def capabilities(self) -> Capabilities:
        return replace(
            self.real.capabilities, server_side_cursors=False, rollback_discards_open_streams=False
        )

    @property
    def server_data(self) -> object:
        return getattr(self.real, "server_data", None)

    async def open(self) -> None:
        """The pool is open."""

    async def close(self) -> None:
        """``rolled_back()`` closes the pool, or leaves it open."""

    def is_disconnect(self, exc: BaseException) -> bool:
        return (
            exc is self.lost_by or isinstance(exc, TransactionLost) or self.real.is_disconnect(exc)
        )

    def pool_stats(self) -> PoolStats:
        stats = getattr(self.real, "pool_stats", None)
        return PoolStats(0, 0, 0) if stats is None else stats()

    @asynccontextmanager
    async def connection(self) -> AsyncGenerator[_Lease]:
        await self.turns.take()
        lease = _Lease(self)
        self._leases.add(lease)
        try:
            yield lease
        finally:
            await lease.end()
            self._leases.discard(lease)

    # -- the transaction of the test ---------------------------------------------------------
    async def start(self) -> None:
        """Borrow the connection and open the transaction."""
        manager = self.real.connection()
        raw = await manager.__aenter__()
        try:
            await raw.begin()
            await raw.savepoint(_START)
            self._raw = raw
            await self._mark_newest()
            await self.check_constraints_at_once()
        except BaseException as exc:
            self._raw = None
            try:  # a second cancel must not keep the connection from the pool
                await to_the_end(_give_back(manager, exc))
            except Exception as failure:
                exc.add_note(f"returning the connection also raised {describe_error(failure)}")
            raise
        self._manager = manager

    async def stop(self, leaver: asyncio.Task[Any] | None) -> Exception | None:
        """Take the connection back, roll back and return it. What the test has to be told is returned, not raised."""
        turns = self.turns
        left = turns.names()
        turns.close()
        is_free = await self._take_back(leaver)
        raw, manager = self._raw, self._manager
        assert raw is not None
        assert manager is not None
        not_returned: Exception | None = None
        try:
            if is_free:
                with suppress(Exception):  # reported below
                    async with asyncio.timeout(ROLLBACK_LIMIT):
                        await self._own("rollback_to_savepoint", _START, last=True)
                with suppress(
                    Exception
                ):  # nothing is left to undo: this only frees the locks earlier
                    async with asyncio.timeout(ROLLBACK_LIMIT):
                        await raw.rollback()
            else:  # the pool would send its own ROLLBACK, and lend it to the next test
                await self.discard()
        finally:
            try:
                await _give_back(manager)
            except Exception as exc:
                not_returned = exc
        lost, self.lost_by = self.lost_by, None
        error: Exception | None = None
        try:
            if lost is not None:
                error = self._lost_error(left)
                error.__cause__ = lost
            elif left:
                error = RuntimeError(
                    f"rolled_back() ended while a query was under way or waited in {', '.join(left)}: await every task"
                    " before the test ends"
                )
            else:
                return not_returned
            if not_returned is not None:
                error.add_note(
                    f"returning the connection also raised {describe_error(not_returned)}"
                )
            return error
        finally:
            del lost, error, not_returned  # their tracebacks may have this frame

    async def discard(self) -> None:
        """Close the connection of the test, which loses its transaction."""
        self._lose(InterfaceError("the connection was discarded"))
        assert self._raw is not None
        await self._raw.discard()

    async def _take_back(self, leaver: asyncio.Task[Any] | None) -> bool:
        """Whether the connection is free. A cancelled statement needs its time to end, whatever the limit of the test is:
        one more on the same connection would meet it, which has crashed python-oracledb."""
        for cancel in (False, True):
            holder = self._user(leaver)
            if holder is None:
                break
            if cancel:
                holder.cancel("rolled_back() ended")
                for helper in self.helpers:
                    helper.cancel("rolled_back() ended")
                for lease in self._leases:  # code that catches the cancel must not send another one
                    lease.refuse()
            del holder
            with suppress(TimeoutError):
                async with asyncio.timeout(ROLLBACK_LIMIT if cancel else self.limit):
                    await self.turns.idle.wait()
        # Not whether the wait ran out: the connection may have become free in the same moment.
        is_free = self._user(leaver) is None
        if not is_free:
            self._lose(TimeoutError("a cancelled statement did not end"))
        for lease in list(self._leases):
            lease.revoke()
        return is_free

    def _user(self, leaver: asyncio.Task[Any] | None) -> asyncio.Task[Any] | None:
        """The task that may still use the connection. One that has ended will not, and never gives it back."""
        holder = self.turns.holder
        if self.turns.idle.is_set() or holder is None or holder is leaver or holder.done():
            return None
        return holder

    @property
    def limit(self) -> float:
        """For what must end, also when borrowers may wait for ever."""
        return DEFAULT_TIMEOUT if self.turns.timeout is None else self.turns.timeout

    def test_ended(self) -> None:
        """From now on a cancel no longer interrupts a unit, which would lose the transaction of a test that passed."""
        self._ending = True

    async def pause(self) -> None:
        """Wait for the unit that runs, and hold the next one back: a task that is cancelled now loses no transaction.
        A unit that takes longer than the limit is not waited for."""
        self._go_on.clear()
        with suppress(TimeoutError):
            async with asyncio.timeout(self.limit):
                await self._quiet.wait()

    def resume(self) -> None:
        self._go_on.set()

    async def unit[T](self, work: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """What a borrower asks for, with all that this driver adds to it: a failed statement and its undo, for
        example, between which a cancel would leave the transaction in no state to be used. It runs in a task of its
        own. A cancel of the borrower is handed on to it, as in production, but not when the test is ending: that of
        ``rolled_back()``, and a second one as a ``TaskGroup`` sends it, are raised after the unit."""
        context = contextvars.copy_context()
        context.run(_of_a_driver.set, True)
        helper = asyncio.create_task(self._run_unit(work), context=context)
        self.helpers.add(helper)
        helper.add_done_callback(self.helpers.discard)
        try:
            return await to_the_end(helper, hand_on=lambda: not self._ending)
        finally:
            del helper  # it has the error, whose traceback has this frame

    async def _run_unit[T](self, work: Callable[[], Coroutine[Any, Any, T]]) -> T:
        await self._go_on.wait()
        self._quiet.clear()
        try:
            return await work()
        finally:
            self._quiet.set()

    async def _send(self, name: str, *args: Any) -> Any:
        raw = self._raw
        assert raw is not None
        return await getattr(raw, name)(*args)

    # -- calls -----------------------------------------------------------------------------
    async def call(self, name: str, *args: Any) -> Any:
        """A call of the connection. A cancelled one, or a lost connection, ends the transaction (ADR-0003)."""
        if self.lost_by is not None:
            raise self._lost_error() from self.lost_by
        try:
            return await self._send(name, *args)
        except Exception as exc:
            if self.real.is_disconnect(exc):
                self._lose(exc)
            elif self.traits.may_end_silently:
                await self._ask_whether_it_ended(exc)
            raise
        except BaseException as exc:
            self._lose(exc)
            raise

    async def protected(self, name: str, *args: Any) -> Any:
        """A statement outside a block, which leaves nothing behind when it fails."""
        sid = await self.new_savepoint()
        try:
            result = await self.call(name, *args)
        except Exception as exc:
            with suppress(TransactionLost):
                await self.undo(sid, exc)
            raise
        await self._own("release_savepoint", sid)
        return result

    async def new_savepoint(self) -> str:
        sid = f"asyncopation_t{next(self._numbers)}"
        await self._own("savepoint", sid)
        return sid

    async def undo(self, sid: str, because: BaseException | None = None) -> None:
        await self._own("rollback_to_savepoint", sid, because)
        await self._own("release_savepoint", sid, because)

    async def keep(self, sid: str) -> None:
        await self._own("release_savepoint", sid)

    async def pass_savepoint(self, name: str, sid: str) -> None:
        """A savepoint of ``async_atomic``."""
        await self.call(name, sid)
        await self._mark_newest()

    async def defer_constraints(self) -> None:
        if self.traits.checks_at_commit:
            await self.call("execute", _DEFERRED, None)

    async def check_constraints_at_once(self) -> None:
        """What is open is checked now, and what follows by its statement."""
        if self.traits.checks_at_commit:
            await self.call("execute", _IMMEDIATE, None)

    async def _own(
        self, name: str, sid: str, because: BaseException | None = None, *, last: bool = False
    ) -> None:
        """A savepoint of this driver. That the server does not know one means that something has ended the
        transaction."""
        if self.lost_by is not None:
            raise self._lost_error() from self.lost_by
        try:
            await self._send(name, sid)
        except Exception as exc:
            if not self.real.is_disconnect(exc):
                self.rows_may_stay = True
            self._lose(because or exc)
            raise self._lost_error() from (because or exc)
        except BaseException as exc:
            self._lose(exc)
            raise
        if not last:
            await self._mark_newest()

    async def _mark_newest(self) -> None:
        """Keep a savepoint that is newer than all others. It can be released without a loss, which tells whether the
        transaction is still the one it was set in."""
        if self.traits.may_end_silently:
            try:
                await self._send("savepoint", _NEWEST)
            except BaseException as exc:
                self._lose(exc)
                raise

    async def _ask_whether_it_ended(self, exc: Exception) -> None:
        """MySQL and MariaDB: a deadlock, some lock timeouts and any DDL end the transaction, whose session then goes
        on in a new one."""
        try:
            await self._send("release_savepoint", _NEWEST)
            await self._send("savepoint", _NEWEST)
        except Exception as answer:
            self.rows_may_stay = not self.real.is_disconnect(answer)
            self._lose(exc)
        except BaseException as cancelled:
            self._lose(cancelled)
            raise

    def _lose(self, exc: BaseException) -> None:
        if self.lost_by is None:
            self.lost_by = exc
            if not isinstance(exc, TransactionLost):
                exc.add_note(
                    f"asyncopation: this ended the transaction of rolled_back({self.alias!r})"
                )

    def _lost_error(self, left: Sequence[str] = ()) -> TransactionLost:
        """``left``: the tasks that had the connection, or waited for it, when the test ended."""
        if self.rows_may_stay:
            why = (
                "a statement committed it (DDL, TRUNCATE or COMMIT), or the server rolled it back (a deadlock). Rows of"
                " this test may have stayed in the database"
            )
        else:
            why = (
                "a statement was cancelled while it ran, or the connection was lost. The server rolls back what the"
                " test wrote, unless a statement had committed it before (DDL, TRUNCATE or COMMIT)"
            )
        if left:
            why += (
                f". When rolled_back() ended, a query was under way or waited in {', '.join(left)}"
            )
        return TransactionLost(
            f"the transaction that rolled_back() holds for {self.alias!r} ended before the test: {why}. Such code is"
            " tested with TransactionTestCase"
        )


class _Lease:
    """The connection, while one borrower has it."""

    __slots__ = ("_block", "_driver", "_ended", "_gone", "_refused")

    def __init__(self, driver: RollbackDriver) -> None:
        self._driver = driver
        self._block: str | None = (
            None  # the savepoint that stands for the transaction of the borrower
        )
        self._gone = False  # the connection was given back, for the body of a stream
        self._ended = False
        self._refused = False

    def _own(self) -> RollbackDriver:
        if self._ended or self._gone or self._refused:
            raise InterfaceError(_RETURNED)
        return self._driver

    # -- statements --------------------------------------------------------------------------
    async def fetch_all(self, sql: str, params: Params) -> list[Row]:
        return await self._statement("fetch_all", sql, params)

    async def execute(self, sql: str, params: Params) -> ExecResult:
        return await self._statement("execute", sql, params)

    async def execute_many(self, sql: str, batch: Sequence[Params]) -> ExecResult:
        return await self._statement("execute_many", sql, batch)

    async def _statement(self, name: str, *args: Any) -> Any:
        self._own()
        return await self._driver.unit(partial(self._run_statement, name, *args))

    async def _run_statement(self, name: str, *args: Any) -> Any:
        driver = self._own()  # also after waiting for resume()
        traits = driver.traits
        needs = traits.failure_spoils or (traits.array_leaves_rows and name == "execute_many")
        if needs and self._block is None:
            return await driver.protected(name, *args)
        return await driver.call(name, *args)

    @asynccontextmanager
    async def stream(
        self, sql: str, params: Params, chunk: int
    ) -> AsyncGenerator[AsyncIterator[list[Row]]]:
        """All rows at once: outside a block the connection is then free for the queries of the body."""
        rows = await self._statement("fetch_all", sql, params)
        if self._block is None and not self._driver.turns.in_block:
            self._gone = True
            self._driver.turns.give()
        yield self._chunks(rows, chunk)

    async def _chunks(self, rows: list[Row], chunk: int) -> AsyncIterator[list[Row]]:
        for start in range(0, len(rows), chunk):
            if self._ended:
                raise InterfaceError(_RETURNED)
            yield rows[start : start + chunk]

    # -- transactions ------------------------------------------------------------------------
    async def begin(self) -> None:
        await self._own().unit(self._begin)

    async def commit(self) -> None:
        await self._own().unit(self._commit)

    async def rollback(self) -> None:
        await self._own().unit(self._rollback)

    async def _begin(self) -> None:
        driver = self._own()
        sid = await driver.new_savepoint()
        self._block, driver.turns.in_block = sid, True
        await driver.defer_constraints()

    async def _commit(self) -> None:
        driver = self._own()
        sid = self._leave_block()
        if sid is None:
            return
        try:
            await driver.check_constraints_at_once()
        except Exception as exc:
            with suppress(Exception):
                await driver.undo(sid, exc)
                await driver.check_constraints_at_once()
            raise
        await driver.keep(sid)

    async def _rollback(self) -> None:
        driver = self._own()
        sid = self._leave_block()
        if sid is not None:
            await driver.undo(sid)
            await driver.check_constraints_at_once()

    def _leave_block(self) -> str | None:
        sid, self._block = self._block, None
        self._driver.turns.in_block = False
        return sid

    async def savepoint(self, sid: str) -> None:
        await self._pass_savepoint("savepoint", sid)

    async def release_savepoint(self, sid: str) -> None:
        await self._pass_savepoint("release_savepoint", sid)

    async def rollback_to_savepoint(self, sid: str) -> None:
        await self._pass_savepoint("rollback_to_savepoint", sid)

    async def _pass_savepoint(self, name: str, sid: str) -> None:
        driver = self._own()
        await driver.unit(partial(driver.pass_savepoint, name, sid))

    async def discard(self) -> None:
        if not (self._ended or self._gone or self._refused):
            await self._driver.discard()

    # -- giving it back ----------------------------------------------------------------------
    async def end(self) -> None:
        """A block that is still open is undone, as a pool does. No error: the one of the borrower counts, and a loss is
        reported when the test ends."""
        if self._ended:
            return
        try:
            if not self._gone and self._block is not None:
                with suppress(Exception):
                    await self.rollback()
        finally:
            self.revoke()

    def refuse(self) -> None:
        """No call any more. The connection is not free before the one under way has ended."""
        self._refused = True

    def revoke(self) -> None:
        if not self._ended:
            self._ended = True
            if not self._gone:
                self._driver.turns.give()


_of_a_driver: ContextVar[bool] = ContextVar("asyncopation_of_a_driver", default=False)


def is_of_a_driver(task: asyncio.Task[Any]) -> bool:
    """A unit, or what the real driver began in one, such as a call of python-oracledb. Who waits for it cancels it."""
    return task.get_context().get(_of_a_driver, False)


def named(task: asyncio.Task[Any]) -> str:
    name = getattr(task.get_coro(), "__qualname__", None)
    return f"task {task.get_name()!r}" + ("" if name is None else f" ({name})")


async def _give_back(
    manager: AbstractAsyncContextManager[Any], exc: BaseException | None = None
) -> None:
    await manager.__aexit__(
        None if exc is None else type(exc), exc, None if exc is None else exc.__traceback__
    )


async def to_the_end[T](
    work: Coroutine[Any, Any, T] | asyncio.Future[T], *, hand_on: Callable[[], bool] = lambda: False
) -> T:
    """The result of ``work``, which goes on when this task is cancelled, unless ``hand_on()`` says to cancel it too.
    The cancellation is raised after it."""
    task = asyncio.ensure_future(work)
    cancelled: asyncio.CancelledError | None = None
    try:
        while not task.done():
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError as exc:
                cancelled = exc
                if hand_on():
                    task.cancel(*exc.args)
        if cancelled is None or (task.cancelled() and hand_on()):
            return task.result()  # raises the cancellation of ``work``, with its notes
        if not task.cancelled():
            task.exception()  # read: the cancellation is what the caller gets
        raise cancelled
    finally:
        del cancelled, task, work  # an error, whose traceback has this frame

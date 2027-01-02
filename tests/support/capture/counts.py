"""Query counts of one evaluation, per configured alias, for the differential runners (#9).

Every differential outcome carries its counts, so comparing two outcomes compares the number of
queries each side ran (ADR-0005 Decision 2 counting on both sides). The sync ORM is counted with
Django's own `CaptureQueriesContext` in the worker thread that runs it; asyncopation with
`asyncopation.testing.capture_queries` in the evaluating task. Django core async (the REFERENCE
evaluators, `sync_to_async` under the hood) runs in the thread-sensitive worker thread, so it is
counted there with `CaptureQueriesContext` too (`thread_counted`); never count it inside a
`gather`, where siblings would share that thread's connection.

The counts are a tuple `((alias, n), ...)` in `settings.DATABASES` order rather than a sum, so a
query sent to the wrong alias does not cancel out.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from types import TracebackType

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import connections
from django.test.utils import CaptureQueriesContext

from asyncopation.testing import QueryCapture, capture_queries
from tests.support.bare_select import SELECT_1, SELECT_2, SELECT_3
from tests.support.seeded import in_sync

type Counts = tuple[tuple[str, int], ...]


def aliases() -> tuple[str, ...]:
    return tuple(settings.DATABASES)


def fresh_capture(alias: str) -> CaptureQueriesContext:
    """Django's `CaptureQueriesContext` for `alias` in the calling thread, with that connection's
    query log emptied first. The sync side always runs in asgiref's one thread-sensitive worker
    thread, whose connection object (and its `queries_log`, a `deque(maxlen=9000)` nothing else
    clears) lives for the whole session: once 9000 queries were logged, a capture would see a
    full log (Django warns, `filterwarnings = error` fails the test, or the count comes out
    short). Django's `TransactionTestCase` clears it after every test for the same reason.

    The capture keeps its queries when the block exits (`_FrozenCapture`): Django's slices the
    live log by index, so the next `fresh_capture` would change what an earlier one reports.

    Two things this count cannot survive:
    - another capture of the same connection still open (its `force_debug_cursor` is on): emptying
      the log would move the queries that capture slices by index, so this raises instead;
    - closing and reopening the connection inside the block: Django logs the new connection's
      setup statements (MySQL's `SET SESSION TRANSACTION ISOLATION LEVEL`, ...) while the capture
      forces the debug cursor, so they are counted as the block's queries. No differential does
      this; `tests.support.capture.broken` does it on purpose, since `assertNumQueries` counts
      them too."""
    connection = connections[alias]
    if connection.force_debug_cursor:
        raise RuntimeError(f"another query capture of {alias!r} is still open in this thread")
    connection.queries_log.clear()
    return _FrozenCapture(connection)


class _FrozenCapture(CaptureQueriesContext):
    """`CaptureQueriesContext` whose `captured_queries` (and so `len()`, iteration and indexing)
    are copied from the log at exit, also when the block raised."""

    _frozen: list[dict[str, str]] | None = None

    def __enter__(self) -> _FrozenCapture:
        self._frozen = None
        try:
            super().__enter__()
        except BaseException:
            # Django's `__enter__` turns the debug cursor on before `ensure_connection()`; when
            # connecting fails, no `__exit__` turns it off, and every later capture of this
            # connection would count as nested (`fresh_capture` raises).
            self.connection.force_debug_cursor = self.force_debug_cursor
            raise
        return self

    def __exit__(  # ty: ignore[lost-keyword-for-regular-parameter] - Django 6.1's runtime parameter is traceback
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        super().__exit__(exc_type, exc_value, traceback)
        self._frozen = list(super().captured_queries)

    @property
    def captured_queries(self) -> list[dict[str, str]]:
        return super().captured_queries if self._frozen is None else self._frozen


class SyncCounter:
    """`with SyncCounter() as counter:` in the thread running the sync ORM; `counter.counts`
    once the block exited. Entering opens the thread's connections first (Django's
    `CaptureQueriesContext` does), so connection setup is not counted."""

    def __init__(self) -> None:
        self._stack = contextlib.ExitStack()
        self._contexts: list[tuple[str, CaptureQueriesContext]] = []

    def __enter__(self) -> SyncCounter:
        with contextlib.ExitStack() as stack:
            for alias in aliases():
                context = stack.enter_context(fresh_capture(alias))
                self._contexts.append((alias, context))
            self._stack = stack.pop_all()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._stack.__exit__(exc_type, exc, tb)

    @property
    def counts(self) -> Counts:
        return tuple((alias, len(context)) for alias, context in self._contexts)

    def sql(self, alias: str) -> list[str]:
        """The SQL of the queries counted on ``alias``, in order."""
        return [
            query["sql"] for name, context in self._contexts if name == alias for query in context
        ]


class AsyncCounter:
    """`with AsyncCounter() as counter:` around asyncopation calls in the evaluating task."""

    def __init__(self) -> None:
        self._stack = contextlib.ExitStack()
        self._captures: list[tuple[str, QueryCapture]] = []

    def __enter__(self) -> AsyncCounter:
        with contextlib.ExitStack() as stack:
            for alias in aliases():
                capture = stack.enter_context(capture_queries(alias))
                self._captures.append((alias, capture))
            self._stack = stack.pop_all()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._stack.__exit__(exc_type, exc, tb)

    @property
    def counts(self) -> Counts:
        return tuple((alias, len(capture)) for alias, capture in self._captures)


@contextlib.asynccontextmanager
async def thread_counted() -> AsyncGenerator[SyncCounter]:
    """`async with thread_counted() as counter:` around Django core async calls: counted with
    `CaptureQueriesContext` in the thread-sensitive worker thread their `sync_to_async` calls run
    in. The thread's connections are closed afterwards (dropping the test database would hang)."""
    counter = SyncCounter()

    def leave() -> None:
        try:
            counter.__exit__(None, None, None)
        finally:
            connections.close_all()

    try:  # entering inside: a cancelled entry still leaves (`leave` runs after it in that thread)
        await sync_to_async(counter.__enter__)()
        yield counter
    finally:
        # Shielded: asgiref cancels a job still queued for the thread when its caller is
        # cancelled, so a second cancellation while `leave` waits would skip it and leave the
        # captures open (the debug cursor on, every later `fresh_capture` refused). The shielded
        # task submits the job on the next loop iteration, so it still runs, in submission order.
        await asyncio.shield(sync_to_async(leave)())


def counted_sync[T](run: Callable[[], T]) -> tuple[T, Counts]:
    """``run()`` and its counts, in the thread that runs the sync ORM (inside `in_sync`)."""
    with SyncCounter() as counter:
        value = run()
    return value, counter.counts


async def counted_async[T](run: Callable[[], Awaitable[T]]) -> tuple[T, Counts]:
    """``await run()`` and its counts, in the evaluating task."""
    with AsyncCounter() as counter:
        value = await run()
    return value, counter.counts


async def fill_worker_query_log() -> None:
    """Fill the query log of the sync worker thread's default connection to its limit (9000
    entries), as a long session does."""

    def fill() -> None:
        connection = connections["default"]
        connection.queries_log.extend([{"sql": "-", "time": "0.000"}] * connection.queries_limit)

    await sync_to_async(fill)()


@dataclass(frozen=True)
class Kept:
    """What an earlier `fresh_capture` reports before and after a later one emptied the log."""

    before: list[str]
    after: list[str]


async def capture_after_a_later_one() -> Kept:
    """One `SELECT 1` captured, then a second capture with two statements and no reconnect in
    between (the log the first one sliced is emptied and refilled)."""

    def run() -> Kept:
        connection = connections["default"]
        with fresh_capture("default") as first, connection.cursor() as cursor:
            cursor.execute(SELECT_1)
        before = [query["sql"] for query in first]
        with fresh_capture("default"), connection.cursor() as cursor:
            cursor.execute(SELECT_2)
            cursor.execute(SELECT_3)
        return Kept(before, [query["sql"] for query in first])

    return await in_sync(run)  # closes the worker thread's connection afterwards


async def capture_kept_after_an_error() -> Kept:
    """A capture whose block raised after one `SELECT 1`, before and after a later capture emptied
    the log (the queries are frozen on the error path too)."""

    def run() -> Kept:
        connection = connections["default"]
        first = fresh_capture("default")
        with contextlib.suppress(ZeroDivisionError), first, connection.cursor() as cursor:
            cursor.execute(SELECT_1)
            _ = 1 / 0
        before = [query["sql"] for query in first]
        with fresh_capture("default"), connection.cursor() as cursor:
            cursor.execute(SELECT_2)
            cursor.execute(SELECT_3)
        return Kept(before, [query["sql"] for query in first])

    return await in_sync(run)


async def capture_entered_twice() -> Kept:
    """One capture entered twice: what it reports inside the second block (before it exits) and
    after (`before` must not be the first block's frozen queries)."""

    def run() -> Kept:
        connection = connections["default"]
        connection.queries_log.clear()
        capture = _FrozenCapture(connection)
        with capture, connection.cursor() as cursor:
            cursor.execute(SELECT_1)
        with capture, connection.cursor() as cursor:
            cursor.execute(SELECT_2)
            cursor.execute(SELECT_3)
            before = [query["sql"] for query in capture]
        return Kept(before, [query["sql"] for query in capture])

    return await in_sync(run)


async def nested_fresh_capture() -> str:
    """The error a `fresh_capture` raises inside another capture of the same connection."""

    def run() -> str:
        with fresh_capture("default"):
            try:
                fresh_capture("default")
            except RuntimeError as exc:
                return str(exc)
        return ""

    return await in_sync(run)


@dataclass(frozen=True)
class AfterCancelling:
    """A cancelled `thread_counted` block: the error its task ended with, and whether the worker
    thread's debug cursor was left on (every later `fresh_capture` would be refused)."""

    error: str
    debug_cursor_left_on: bool


async def _yield_to_others() -> None:
    for _ in range(3):
        await asyncio.sleep(0)


async def thread_counted_cancelled(where: str) -> AfterCancelling:
    """Cancel a `thread_counted` block: `"entering"` - while its entry runs in the worker thread
    (held in `ensure_connection`), so its caller is cancelled before the entry finished;
    `"leaving"` - in its body, then a second time while its exit is queued behind an occupied
    worker thread (only the `asyncio.shield` around the exit survives this one)."""
    from tests.support.aio import wait_until

    entered, release, holding = asyncio.Event(), threading.Event(), threading.Event()

    async def block() -> None:
        async with thread_counted():
            entered.set()
            await asyncio.Event().wait()

    def hold_the_entry() -> None:
        connection = connections["default"]
        original = connection.ensure_connection

        def held() -> None:
            del connection.ensure_connection
            holding.set()
            release.wait()
            original()

        connection.ensure_connection = held

    async def is_holding() -> bool:
        return holding.is_set()

    task: asyncio.Task[None] | None = None
    occupied: asyncio.Future[bool] | None = None
    try:  # the worker thread is released whatever happens, or every later `in_sync` would hang
        if where == "entering":
            await sync_to_async(hold_the_entry)()
            task = asyncio.create_task(block())
            await wait_until(is_holding)
            task.cancel()
            await _yield_to_others()  # the caller is cancelled while the entry still runs
        else:
            task = asyncio.create_task(block())
            async with asyncio.timeout(5):
                await entered.wait()
            occupied = asyncio.ensure_future(sync_to_async(release.wait)())
            task.cancel()
            await _yield_to_others()  # the task reaches the exit of its `finally` and waits there
            task.cancel()
            await _yield_to_others()  # the task takes the second cancellation while its exit waits
    except BaseException:
        if task is not None:  # a failed setup: do not leave the block waiting
            task.cancel()
        raise
    finally:
        release.set()
        if occupied is not None:
            await occupied
    try:
        await task
    except asyncio.CancelledError as exc:
        error = type(exc).__name__
    else:
        error = ""

    def debug_cursor_on() -> bool:
        on = connections["default"].force_debug_cursor
        connections["default"].force_debug_cursor = False  # a regression fails this check only
        return on

    return AfterCancelling(error, await in_sync(debug_cursor_on))


@dataclass(frozen=True)
class FailedEntry:
    error: str
    debug_cursor_left_on: bool


async def capture_entered_while_connecting_fails() -> FailedEntry:
    """A `fresh_capture` entered while opening the connection fails (``ensure_connection`` made to
    raise once): the error and whether the debug cursor was left on."""
    from django.db import OperationalError

    def run() -> FailedEntry:
        connection = connections["default"]

        def refuse() -> None:
            raise OperationalError("connecting failed")

        connection.ensure_connection = refuse
        try:
            with fresh_capture("default"):
                pass
        except OperationalError as exc:
            error = type(exc).__name__
        else:
            error = ""
        finally:
            del connection.ensure_connection
        left_on = connection.force_debug_cursor
        connection.force_debug_cursor = False  # a regression fails this check only, not the rest
        return FailedEntry(error, left_on)

    return await in_sync(run)

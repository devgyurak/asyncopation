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

import contextlib
from collections.abc import AsyncGenerator
from types import TracebackType

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import connections
from django.test.utils import CaptureQueriesContext

from asyncopation.testing import QueryCapture, capture_queries

type Counts = tuple[tuple[str, int], ...]


def aliases() -> tuple[str, ...]:
    return tuple(settings.DATABASES)


def fresh_capture(alias: str) -> CaptureQueriesContext:
    """Django's `CaptureQueriesContext` for `alias` in the calling thread, with that connection's
    query log emptied first. The sync side always runs in asgiref's one thread-sensitive worker
    thread, whose connection object (and its `queries_log`, a `deque(maxlen=9000)` nothing else
    clears) lives for the whole session: once 9000 queries were logged, a capture would see a
    full log (Django warns, `filterwarnings = error` fails the test, or the count comes out
    short). Django's `TransactionTestCase` clears it after every test for the same reason."""
    connection = connections[alias]
    connection.queries_log.clear()
    return CaptureQueriesContext(connection)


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
    await sync_to_async(counter.__enter__)()

    def leave() -> None:
        try:
            counter.__exit__(None, None, None)
        finally:
            connections.close_all()

    try:
        yield counter
    finally:
        await sync_to_async(leave)()


async def fill_worker_query_log() -> None:
    """Fill the query log of the sync worker thread's default connection to its limit (9000
    entries), as a long session does."""

    def fill() -> None:
        connection = connections["default"]
        connection.queries_log.extend([{"sql": "-", "time": "0.000"}] * connection.queries_limit)

    await sync_to_async(fill)()

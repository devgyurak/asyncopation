"""Async query capture (ADR-0005 Decision 7, issue #9): ``capture_queries()`` and
``assert_num_queries(n)``, the capture itself built only on the public observer API
(``asyncopation.connection.observe``).

Both are context managers for ``with`` and ``async with`` (entering and exiting do no I/O). They
count what Django 6.1's ``CaptureQueriesContext`` counts (ADR-0005 Decision 2): every statement,
every stream, every SAVEPOINT / RELEASE SAVEPOINT / ROLLBACK TO SAVEPOINT and every BEGIN / COMMIT
/ ROLLBACK (Django logs those through ``debug_transaction``), including a call that failed, a
query an interceptor answered without the driver and a call an observer stopped before the
driver. The server-info probe does not pass the executors, so it is not counted (Django's capture
opens its connection before it starts counting).

Differences from Django, by design:

- The scope is the task tree of the block (the ``observe()`` contextvar), not a connection: queries
  of ``gather`` children are captured, a capture inside a child sees only that child, and only
  queries run by asyncopation are captured (Django's sync ORM and Django core async, which runs the
  sync ORM through ``sync_to_async``, are not).
- ``sql`` is the statement as the caller passed it, placeholders unsubstituted, and transaction
  control has the descriptive text of ADR-0005 Decision 1 (``BEGIN``, ``SAVEPOINT <sid>``):
  compare counts, not SQL text, with Django.
- Entries are ``CapturedQuery`` objects (``time`` a float in seconds), not dicts.
- The capture is frozen when its block exits, also when the block raised (Django's view of a block
  that raised keeps growing).
- A statement, stream or savepoint call the ``async_atomic`` rollback gate refuses (ADR-0011
  Decision 8) is refused before the executors' ``_run`` and is not counted; Django logs the
  refused call, so ``assertNumQueries`` counts it.
- A broken transaction inside ``async_atomic``: when a call of the block other than its outermost
  COMMIT / ROLLBACK (a statement, stream or savepoint call) lost the connection or was cancelled
  while it ran, the driver closed the connection and the server rolls back by itself, so no COMMIT,
  ROLLBACK or savepoint call follows or is counted, and a later call in the block is refused before
  ``_run`` and not counted either. When the outermost COMMIT or ROLLBACK is the first call to find
  the connection lost, that call is sent and counted once, failed. Django counts the ROLLBACK it
  still tries after a lost connection, or the COMMIT and then the ROLLBACK when the block exits
  without an exception and is not marked for rollback (and, on MySQL / MariaDB, the later calls in
  the block and its reconnection's setup statement as the block exits). For a block that ran one
  statement before the connection was lost (pinned by integration tests; MySQL / MariaDB in
  brackets): a statement or stream that finds the loss counts 4 (5) in Django and 3 here, 5 (6) and
  3 when the block caught its error, and one later statement adds one in Django on MySQL / MariaDB
  only; a nested block's RELEASE SAVEPOINT that finds it counts 5 (7) and 4; a COMMIT that finds it
  4 (5) and 3, a ROLLBACK 3 (4) and 3.
- Inside Django's ``TestCase`` the sync ``atomic()`` is a savepoint of the test's transaction,
  while ``async_atomic`` runs its own transaction on its own connection (outside the test's
  transaction): a block that rolls back counts 4 queries in Django (SAVEPOINT, the query, ROLLBACK
  TO SAVEPOINT, RELEASE SAVEPOINT) and 3 here (BEGIN, the query, ROLLBACK); a block that commits
  counts the same on both sides.

A ``query_finished`` event is matched to its ``query_started`` by the identity of the ``sql``,
``params`` and ``queue_time`` objects it carries over (ADR-0005 Decision 7). Calls on pinned
connections of sibling tasks share the ``queue_time`` object ``0.0``: two such calls with the same
SQL object (``BEGIN``, a literal) that overlap may swap their ``rowcount`` / ``error`` / ``time``,
never the count.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from types import TracebackType
from typing import Any, overload

from django.conf import settings

from asyncopation._django.query import ConnectionDoesNotExist
from asyncopation.connection import QueryEvent, observe

__all__ = ["CapturedQuery", "QueryCapture", "assert_num_queries", "capture_queries"]


@dataclass(frozen=True, slots=True)
class CapturedQuery:
    """One captured query (a statement, a stream or a transaction-control call).

    ``sql`` and ``params`` are those of the call (``params`` is ``None`` unless the capture asked
    for parameters or ``settings.DEBUG`` is true; ``many`` is true for ``execute_many``, whose
    ``params`` is the batch). ``rowcount`` / ``error`` / ``time`` come from the query's
    ``query_finished`` event (``time`` is its ``query_time`` in seconds): until the query finished
    inside the block - a stream still open at exit - ``time`` and ``rowcount`` stay ``None``. A
    failed query has its exception as ``error`` (which keeps its traceback alive) and ``rowcount``
    ``None``.
    """

    sql: str
    params: Any
    many: bool
    rowcount: int | None
    error: BaseException | None
    time: float | None


class QueryCapture:
    """The single-use context manager ``capture_queries()`` returns: the queries of the
    ``using`` alias started in this task (and the tasks it starts) while the block runs.

    ``len()``, iteration, indexing and ``captured_queries`` work like Django's
    ``CaptureQueriesContext``, live inside the block and frozen once it exited."""

    __slots__ = ("_frozen", "_observation", "_open", "_queries", "_using")

    def __init__(self, using: str = "default", *, params: bool = False) -> None:
        self._using = _checked_alias(using)
        self._queries: list[CapturedQuery] = []
        self._open: list[tuple[QueryEvent, int]] = []
        """Started events not finished yet, with the index of their entry."""
        self._frozen = False
        self._observation = observe(self._on_event, params=params)

    # -- observer ---------------------------------------------------------------------------
    def _on_event(self, event: QueryEvent) -> None:
        if self._frozen or event.alias != self._using:
            return  # both event kinds count: Django logs BEGIN / COMMIT / ROLLBACK too
        if event.name == "query_started":
            self._open.append((event, len(self._queries)))
            self._queries.append(
                CapturedQuery(event.sql, event.params, event.many, None, None, None)
            )
            return
        for position, (started, index) in enumerate(self._open):
            # A finished event carries its start's own sql / params / queue_time objects (ADR-0005
            # Decision 7): identity tells overlapping calls with equal SQL apart.
            if (
                started.sql is event.sql
                and started.params is event.params
                and started.queue_time is event.queue_time
                and started.many == event.many
            ):
                del self._open[position]
                self._queries[index] = replace(
                    self._queries[index],
                    rowcount=event.rowcount,
                    error=event.error,
                    time=event.query_time,
                )
                return

    # -- context manager --------------------------------------------------------------------
    def __enter__(self) -> QueryCapture:
        self._observation.__enter__()  # RuntimeError when entered a second time
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._frozen = True
        self._open.clear()
        self._observation.__exit__(exc_type, exc, tb)

    async def __aenter__(self) -> QueryCapture:
        return self.__enter__()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.__exit__(exc_type, exc, tb)

    # -- sequence ---------------------------------------------------------------------------
    @property
    def captured_queries(self) -> list[CapturedQuery]:
        """A copy of the captured queries, in the order they started."""
        return list(self._queries)

    def __len__(self) -> int:
        return len(self._queries)

    def __iter__(self) -> Iterator[CapturedQuery]:
        return iter(list(self._queries))

    @overload
    def __getitem__(self, index: int) -> CapturedQuery: ...
    @overload
    def __getitem__(self, index: slice) -> list[CapturedQuery]: ...
    def __getitem__(self, index: int | slice) -> CapturedQuery | list[CapturedQuery]:
        return self._queries[index]

    def __repr__(self) -> str:
        return f"<QueryCapture using={self._using!r} queries={len(self._queries)}>"


class _NumQueriesAssertion(QueryCapture):
    """``assert_num_queries(n)``: a ``QueryCapture`` that compares its count with ``n`` on exit."""

    __slots__ = ("_expected",)

    def __init__(self, expected: int, using: str) -> None:
        super().__init__(using)
        self._expected = expected

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        super().__exit__(exc_type, exc, tb)
        if exc_type is not None:
            return  # as Django: the block's own exception propagates, nothing is asserted
        executed, expected = len(self), self._expected
        if executed != expected:
            # What Django's ``assertEqual(executed, n, msg)`` raises (``longMessage``).
            listed = "\n".join(f"{number}. {query.sql}" for number, query in enumerate(self, 1))
            raise AssertionError(
                f"{executed} != {expected} : {executed} queries executed, {expected} expected\n"
                f"Captured queries were:\n{listed}"
            )


def capture_queries(using: str = "default", *, params: bool = False) -> QueryCapture:
    """``with capture_queries() as captured:`` (or ``async with``) - the queries of ``using``
    started in this task and the tasks it starts until the block exits, as ``CapturedQuery``
    entries. ``params=True`` keeps the statement parameters (otherwise ``None`` unless
    ``settings.DEBUG``). An alias missing from ``settings.DATABASES`` raises
    ``ConnectionDoesNotExist``. Single use: entering the same capture twice raises
    ``RuntimeError``."""
    return QueryCapture(using, params=params)


def assert_num_queries(n: int, *, using: str = "default") -> QueryCapture:
    """``with assert_num_queries(n):`` (or ``async with``) - raise ``AssertionError`` when the
    block ran another number of queries than ``n`` on ``using``, with Django's
    ``assertNumQueries`` message (the captured SQL as passed, numbered). A block that raised is
    not checked: its exception propagates. ``n`` must be an ``int`` >= 0. Binds the capture
    (``as captured``)."""
    if isinstance(n, bool) or not isinstance(n, int):
        raise TypeError(f"assert_num_queries() expects an int number of queries, got {n!r}")
    if n < 0:
        raise ValueError(f"assert_num_queries() expects a number of queries >= 0, got {n}")
    return _NumQueriesAssertion(n, using)


def _checked_alias(using: str) -> str:
    """``using`` itself; ``TypeError`` for a non-string, ``ConnectionDoesNotExist`` (the message
    of ``connections[alias]``) for an alias that is not in ``settings.DATABASES``. Not checked
    while settings are not configured (no settings import on the event loop, as in
    ``connection.hooks``; no query can run then anyway).

    The public ``settings.DATABASES`` is the source, not asyncopation's lifecycle: ADR-0005
    Decision 7 builds the capture itself on the public observer API only (the error class is
    Django's, through ``_django.query``), and the lifecycle refuses to answer before
    ``configure()``, which a unit test with a ``RecordingDriver`` may never call."""
    if not isinstance(using, str):
        raise TypeError(f"the database alias must be a str, got {using!r}")
    if settings.configured and using not in settings.DATABASES:
        raise ConnectionDoesNotExist(f"The connection '{using}' doesn't exist.")
    return using

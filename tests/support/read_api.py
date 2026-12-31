"""Sync ORM vs `aq(...)` for the read APIs (`aget`, `afirst`, `acount`, `aexists`, `async for`).

Unlike `run_differential`, an error is compared by type **and message**: the messages of
`DoesNotExist` / `MultipleObjectsReturned` are part of Django's contract (control flow lives here).
Every reading carries the number of queries it ran per alias (`tests.support.capture.counts`), so
comparing two readings compares query counts too (#9).
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any

from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist
from django.db import DatabaseError, NotSupportedError, transaction
from django.db.models.expressions import RawSQL

from asyncopation import aq
from asyncopation.connection import registry
from asyncopation.connection.executor import pin
from asyncopation.transaction import async_atomic
from harness.settings import VENDOR
from tests.support.aio import collect, gather_or_stop_all, stop_all, wait_until
from tests.support.alist_cases import ALIAS, pool_in_use, wait_pool_settled
from tests.support.alist_probe import recorded_statements
from tests.support.capture.counts import AsyncCounter, Counts, SyncCounter
from tests.support.connect_counter import count_sync_connection_attempts
from tests.support.live_backend import client_is_open, pinned_client
from tests.support.oracle_admin import SESSION_OF_ORACLE
from tests.support.seeded import in_sync
from tests.support.slow_sql import (
    SLEEP_SECONDS,
    new_token,
    sleep_sql,
    statements_running,
)
from tests.support.snapshot import Snapshot, snapshot_result

type Build = Callable[[], Any]

SYNC_NAMES = {
    "alist": "list",
    "aget": "get",
    "afirst": "first",
    "acount": "count",
    "aexists": "exists",
}


@dataclass(frozen=True)
class Reading:
    """A result (as a snapshot) or an error (type and message), and the queries it ran."""

    value: Snapshot | None
    error: tuple[str, str] | None
    queries: Counts

    @property
    def error_type(self) -> str | None:
        return None if self.error is None else self.error[0]

    @property
    def message(self) -> str:
        return "" if self.error is None else self.error[1]


@dataclass(frozen=True)
class Pair:
    sync: Reading
    async_: Reading

    @property
    def agree(self) -> bool:
        return self.sync == self.async_

    @property
    def refused_by_the_database(self) -> bool:
        """Two equal errors of the server compare nothing. `NotSupportedError` is Django's own, raised before it asks."""
        name = self.sync.error_type or ""
        return name.startswith("django.db.utils.") and not name.endswith(".NotSupportedError")


def _error(exc: BaseException) -> tuple[str, str]:
    return f"{type(exc).__module__}.{type(exc).__qualname__}", str(exc)


def _sync_call(build: Build, op: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
    queryset = build()
    if op == "alist":
        return list(queryset)
    return getattr(queryset, SYNC_NAMES[op])(*args, **kwargs)


async def sync_reading(function: Callable[[], Any]) -> Reading:
    """`function()` (sync ORM) in a worker thread, counted there with `CaptureQueriesContext`."""

    def evaluate() -> Reading:
        with SyncCounter() as counter:
            try:
                value, error = snapshot_result(function()), None
            except Exception as exc:
                value, error = None, _error(exc)
        return Reading(value, error, counter.counts)

    return await in_sync(evaluate)


async def async_reading(function: Callable[[], Any]) -> Reading:
    """`await function()` (asyncopation), counted with `capture_queries` in this task - inside a
    `gather` child, the queries of that child only."""
    with AsyncCounter() as counter:
        try:
            value, error = snapshot_result(await function()), None
        except Exception as exc:
            value, error = None, _error(exc)
    return Reading(value, error, counter.counts)


async def compare(build: Build, op: str, *args: Any, **kwargs: Any) -> Pair:
    """`build().<sync op>(...)` against `await aq(build()).<op>(...)`, each on a fresh QuerySet."""
    sync = await sync_reading(lambda: _sync_call(build, op, args, kwargs))
    async_ = await async_reading(lambda: getattr(aq(build()), op)(*args, **kwargs))
    return Pair(sync, async_)


def _locked_sync(build: Build, op: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
    with transaction.atomic():
        return _sync_call(build, op, args, kwargs)


async def _locked_async(
    build: Build, op: str, args: tuple[Any, ...], kwargs: dict[str, Any]
) -> Any:
    async with async_atomic(using=ALIAS):
        return await getattr(aq(build()), op)(*args, **kwargs)


async def _pinned_async(
    build: Build, op: str, args: tuple[Any, ...], kwargs: dict[str, Any]
) -> Any:
    async with pin(ALIAS):
        return await getattr(aq(build()), op)(*args, **kwargs)


async def compare_in_pin(build: Build, op: str, *args: Any, **kwargs: Any) -> Pair:
    """The sync side inside `transaction.atomic()`, the async side on a pinned connection with no
    transaction (`pin()` alone: locking reads compile for a non-autocommit connection). The sync
    side counts BEGIN and COMMIT more."""
    sync = await sync_reading(lambda: _locked_sync(build, op, args, kwargs))
    async_ = await async_reading(lambda: _pinned_async(build, op, args, kwargs))
    return Pair(sync, async_)


async def compare_in_transaction(build: Build, op: str, *args: Any, **kwargs: Any) -> Pair:
    """The sync side inside `transaction.atomic()`, the async side inside `async_atomic()`; both
    count BEGIN and COMMIT (or ROLLBACK)."""
    sync = await sync_reading(lambda: _locked_sync(build, op, args, kwargs))
    async_ = await async_reading(lambda: _locked_async(build, op, args, kwargs))
    return Pair(sync, async_)


@dataclass(frozen=True)
class CachedRead:
    """`alist()` first, then `<op>` on the same wrapper: the answer and the queries of `<op>`; and
    the queries of Django's `<op>` on a QuerySet whose cache `list()` filled (#9)."""

    value: Snapshot
    queries: Counts
    sync_queries: Counts


async def read_with_filled_cache(build: Build, op: str) -> CachedRead:
    wrapper = aq(build())
    await wrapper.alist()
    with AsyncCounter() as counter:
        result = await getattr(wrapper, op)()
    sync_queries = await in_sync(lambda: _sync_read_of_a_filled_cache(build, op))
    return CachedRead(snapshot_result(result), counter.counts, sync_queries)


def _sync_read_of_a_filled_cache(build: Build, op: str) -> Counts:
    queryset = build()
    list(queryset)
    with SyncCounter() as counter:
        if op == "alist":
            list(queryset)
        else:
            getattr(queryset, SYNC_NAMES[op])()
    return counter.counts


async def sync_value(build: Build, op: str) -> Snapshot:
    reading = await sync_reading(lambda: _sync_call(build, op, (), {}))
    return reading.value or ()


@dataclass(frozen=True)
class Iterated:
    first: Snapshot
    second: Snapshot
    second_queries: Counts
    sync_second_queries: Counts
    """(#9) Django's second `list()` of one QuerySet."""
    cached: bool


async def iterate_twice(build: Build) -> Iterated:
    """`async for` over a wrapper twice: rows, rows again, queries of the second pass (and of
    Django's second `list()`), cache."""
    wrapper = aq(build())
    first = await collect(wrapper)
    with AsyncCounter() as counter:
        second = await collect(wrapper)
    sync_queries = await in_sync(lambda: _sync_read_of_a_filled_cache(build, "alist"))
    return Iterated(
        snapshot_result(first),
        snapshot_result(second),
        counter.counts,
        sync_queries,
        wrapper.queryset._result_cache is not None,
    )


@dataclass(frozen=True)
class Gathered:
    results: tuple[Reading, ...]
    peak_on_the_server: int  # the most of the three statements seen running on the server at once
    in_use_after: int

    @property
    def errors(self) -> tuple[tuple[str, str] | None, ...]:
        """The error of each read (each child counts its read, so a failure is a reading, not an
        exception out of the gather)."""
        return tuple(reading.error for reading in self.results)


def _slow(build: Build, token: str | None = None) -> Build:
    where = sleep_sql(token or new_token())
    return lambda: build().extra(where=[where])


async def _gather_children(children: Sequence[asyncio.Future[Any]]) -> list[Any]:
    """`gather_or_stop_all` with a bound of three slow statements in a row (and a margin). On
    MySQL / MariaDB a cancelled statement still runs on the server (ADR-0003 Decision 7)."""
    return await gather_or_stop_all(children, within=3 * SLEEP_SECONDS + 10.0)


async def gathered_reads(build: Build) -> Gathered:
    """`acount()`, `afirst()` and `aexists()` of three QuerySets at once, each holding its
    statement for `SLEEP_SECONDS`: all three must run on the server together, on separate
    connections. They share one token and are counted on the server, not in the executor: a task
    counts as in flight before it borrows a connection, so three tasks queued on one connection
    would look concurrent there. Each reading is counted inside its own child task."""
    token = new_token()
    children = [
        asyncio.ensure_future(async_reading(lambda: aq(_slow(build, token)()).acount())),
        asyncio.ensure_future(async_reading(lambda: aq(_slow(build, token)()).afirst())),
        asyncio.ensure_future(async_reading(lambda: aq(_slow(build, token)()).aexists())),
    ]
    peak = 0

    async def all_on_the_server() -> bool:
        nonlocal peak
        peak = max(peak, await statements_running(token))
        return peak >= 3 or any(child.done() for child in children)  # then 3 can no longer run

    try:
        await wait_until(all_on_the_server, within=10.0)
    except TimeoutError:
        pass  # run one after another: `peak` stays below 3 and the tasks still finish
    except BaseException:
        await stop_all(children)  # never leave the statements running behind a failed wait
        raise
    results = tuple(await _gather_children(children))
    await wait_pool_settled()
    return Gathered(results, peak, pool_in_use())


@dataclass(frozen=True)
class OneOfThreeFailed:
    failed: bool  # the gathered reads raised the failing read's database error (not a timeout)
    others_cancelled: int  # how many of the two slow reads were cancelled, not left running
    in_flight_right_after: int  # when the gather returned, before any wait: no slow release
    in_use_right_after: int
    in_use_after: int


async def gathered_reads_with_one_failing(build: Build) -> OneOfThreeFailed:
    """Two slow reads and one that fails at once (an unknown column), gathered the way
    `gathered_reads` gathers them: the failure must cancel the two slow reads and release their
    connections."""
    token = new_token()
    children = [
        asyncio.ensure_future(aq(_slow(build, token)()).acount()),
        asyncio.ensure_future(aq(_slow(build, token)()).afirst()),
        asyncio.ensure_future(aq(build().extra(where=["bogus_col = 1"])).aexists()),
    ]
    failed = False
    try:
        await _gather_children(children)
    except DatabaseError as exc:  # OperationalError (MySQL / MariaDB), ProgrammingError (PG)
        # the unknown-column read, not a slow one (a cancelled child has no exception to compare)
        failed = not children[2].cancelled() and exc is children[2].exception()
    others_cancelled = sum(child.cancelled() for child in children[:2])
    in_flight_right_after, in_use_right_after = registry.in_flight(ALIAS), pool_in_use()
    with contextlib.suppress(TimeoutError):  # a leaked slot then shows in `in_use_after`
        await wait_pool_settled()
    return OneOfThreeFailed(
        failed, others_cancelled, in_flight_right_after, in_use_right_after, pool_in_use()
    )


@dataclass(frozen=True)
class Cancelled:
    cancelled: bool  # the statement reached the server and the task ended cancelled
    in_flight_right_after: int  # when the cancelled task is done, before any wait: no slow release
    in_use_right_after: int
    in_flight_after: int  # once the pool settled
    in_use_after: int
    seconds_to_cancel: float  # from `cancel()` until the task is done
    running_right_after: int  # the statement on the server when the task is done
    gone_before_it_could_end: bool  # it left the server before SLEEP_SECONDS / 2 after the cancel


async def _gone_by(token: str, deadline: float) -> bool:
    """Whether the statement left the server before `deadline` (monotonic). Only psycopg stops a
    cancelled statement on the server, so MySQL/MariaDB take one probe instead of waiting. On
    PostgreSQL a deadline already past means the cancelled task outlived it (a shielded execute, a
    cancel that does nothing): by then the statement has ended by itself, so it did not leave in
    time."""
    if VENDOR != "postgresql":
        return await statements_running(token) == 0
    if deadline <= time.monotonic():
        return False

    async def gone() -> bool:
        return await statements_running(token) == 0

    try:
        await wait_until(gone, within=deadline - time.monotonic())
    except TimeoutError:
        return False
    return True


async def _cancel_in_flight(operation: Callable[[str], Any]) -> Cancelled:
    """Run `operation(token)` as a task, cancel it once its statement is running on the server
    (not merely started in the executor: the pool acquire comes first), then report."""
    token = new_token()
    task = asyncio.ensure_future(operation(token))

    async def on_the_server() -> bool:
        return task.done() or await statements_running(token) >= 1

    try:
        await wait_until(on_the_server, within=10.0)
    except BaseException:
        task.cancel()  # never leave the statement and its connection behind a failed wait
        await asyncio.wait([task])
        raise
    reached_server = not task.done()
    cancelled_at = time.monotonic()
    task.cancel()
    await asyncio.wait([task])
    seconds_to_cancel = time.monotonic() - cancelled_at
    in_flight_right_after, in_use_right_after = registry.in_flight(ALIAS), pool_in_use()
    running_right_after = await statements_running(token)

    gone_in_time = await _gone_by(token, cancelled_at + SLEEP_SECONDS / 2)
    await wait_pool_settled()
    return Cancelled(
        reached_server and task.cancelled(),
        in_flight_right_after,
        in_use_right_after,
        registry.in_flight(ALIAS),
        pool_in_use(),
        seconds_to_cancel,
        running_right_after,
        gone_in_time,
    )


async def cancel_read_in_flight(build: Build, op: str) -> Cancelled:
    """Cancel an `<op>()` (`alist`, `acount`, `afirst`, `aexists`; `aget` with no arguments) while
    its statement runs on the server."""
    return await _cancel_in_flight(lambda token: getattr(aq(_slow(build, token)()), op)())


async def cancel_locking_aget_in_a_pin(build: Build) -> Cancelled:
    """Cancel an `aget()` of a `select_for_update()` QuerySet inside `pin()` while its statement
    runs on the server: leaving the pin must release the pinned connection."""

    async def locking_aget(token: str) -> Any:
        async with pin(ALIAS):
            return await aq(_slow(build, token)().select_for_update()).aget()

    return await _cancel_in_flight(locking_aget)


async def cancel_acount_in_flight(build: Build) -> Cancelled:
    """Cancel an `acount()` while its statement runs on the server."""
    return await cancel_read_in_flight(build, "acount")


@dataclass(frozen=True)
class ReadAfterACancelInAPin:
    timed_out: bool  # the first read was cancelled by its timeout while its statement ran
    first_read_ended: bool  # it returned anyway (a deadline firing after it ended is no cancel)
    next_read: str  # the second read's count, or the qualified class of what it raised
    same_session: bool | None  # the second read ran in the pin's first session (None: it raised)
    in_use_after: int
    same_client: bool = False  # the pin still holds the same open client connection afterwards


_SESSION_ID_SQL = {
    "postgresql": "pg_backend_pid()",
    "mysql": "CONNECTION_ID()",
    "mariadb": "CONNECTION_ID()",
    "oracle": SESSION_OF_ORACLE,
}


async def _session_id(build: Build) -> Any:
    """The server session id of the connection the next read runs on (the pinned one in a pin)."""
    sid = RawSQL(_SESSION_ID_SQL[VENDOR], ())
    return await aq(build().annotate(sid=sid).values_list("sid", flat=True).order_by()).afirst()


async def _expire_once_on_the_server(deadline: asyncio.Timeout, token: str) -> None:
    """Expire `deadline` once the statement carrying `token` runs on the server."""

    async def on_the_server() -> bool:
        return await statements_running(token) >= 1

    await wait_until(on_the_server, within=10.0)
    deadline.reschedule(asyncio.get_running_loop().time())


async def _stop_watcher(watcher: asyncio.Future[None]) -> None:
    """Cancel the watcher and re-raise what it failed with (a probe error, its own timeout)."""
    watcher.cancel()
    (outcome,) = await asyncio.gather(watcher, return_exceptions=True)
    if isinstance(outcome, TimeoutError):  # not to be mistaken for the deadline firing
        raise RuntimeError("the slow statement never showed on the server") from outcome
    if isinstance(outcome, BaseException) and not isinstance(outcome, asyncio.CancelledError):
        raise outcome


async def _cancel_a_read_in_the_pin(build: Build, token: str) -> tuple[bool, bool]:
    """Inside the current pin: an `acount()` cancelled by `asyncio.timeout` once its statement runs
    on the server (the pin owner awaits it; another task may not use the pin). Returns whether it
    timed out and whether it returned anyway (a deadline firing after it ended is no cancel)."""
    timed_out = first_read_ended = False
    try:
        async with asyncio.timeout(None) as deadline:
            watcher = asyncio.ensure_future(_expire_once_on_the_server(deadline, token))
            try:
                await aq(_slow(build, token)()).acount()
                first_read_ended = True
            finally:
                await _stop_watcher(watcher)
    except TimeoutError:
        timed_out = True
    return timed_out, first_read_ended


async def read_after_a_cancelled_read_in_a_pin(build: Build) -> ReadAfterACancelInAPin:
    """Inside one `pin()` (autocommit): an `acount()` cancelled by `asyncio.timeout` while its
    statement runs on the server (the pin owner awaits it; another task may not use the pin), then
    another read on the same pinned connection. psycopg cancels the statement and keeps the
    session; asyncmy closes the connection (ADR-0001 6c, ADR-0003 Decision 7, amended
    2026-11-30), so the rest of the pin cannot use it."""
    token = new_token()
    same_session: bool | None = None
    async with pin(ALIAS) as executor:
        raw = pinned_client(executor)
        before = await _session_id(build)
        timed_out, first_read_ended = await _cancel_a_read_in_the_pin(build, token)
        try:
            next_read = repr(await aq(build()).acount())
            same_session = await _session_id(build) == before
        except Exception as exc:
            next_read = f"{type(exc).__module__}.{type(exc).__qualname__}"
        same_client = pinned_client(executor) is raw and client_is_open(raw)
    with contextlib.suppress(TimeoutError):  # a leaked slot then shows in `in_use_after`
        await wait_pool_settled()
    return ReadAfterACancelInAPin(
        timed_out, first_read_ended, next_read, same_session, pool_in_use(), same_client
    )


@dataclass(frozen=True)
class BeginAfterACancelInAPin:
    timed_out: bool
    first_read_ended: bool
    begin_error: str | None  # the qualified class `begin()` raised on the pinned connection
    broken: bool  # the executor is broken after that `begin()`
    next_read: str  # the next read's count, or the qualified class of what it raised
    in_use_after: int


def _qualified(exc: BaseException) -> str:
    return f"{type(exc).__module__}.{type(exc).__qualname__}"


async def begin_after_a_cancelled_read_in_a_pin(build: Build) -> BeginAfterACancelInAPin:
    """Inside one `pin()` with no transaction: a read cancelled while its statement runs, then
    `begin()` on the pinned connection, then another read (ADR-0001 6c, amended 2026-11-30)."""
    token = new_token()
    begin_error: str | None = None
    async with pin(ALIAS) as executor:
        timed_out, first_read_ended = await _cancel_a_read_in_the_pin(build, token)
        try:
            await executor.begin()
        except Exception as exc:
            begin_error = _qualified(exc)
        broken = executor.broken
        try:
            next_read = repr(await aq(build()).acount())
        except Exception as exc:
            next_read = _qualified(exc)
    with contextlib.suppress(TimeoutError):  # a leaked slot then shows in `in_use_after`
        await wait_pool_settled()
    return BeginAfterACancelInAPin(
        timed_out, first_read_ended, begin_error, broken, next_read, pool_in_use()
    )


async def statements_of(build: Build, op: str) -> list[str]:
    """Executor calls made by one `<op>()` (no arguments) of `build()`."""
    with recorded_statements() as log:
        await getattr(aq(build()), op)()
    return list(log)


async def sync_trio(build: Build) -> tuple[Reading, ...]:
    return (
        await sync_reading(lambda: _sync_call(build, "acount", (), {})),
        await sync_reading(lambda: _sync_call(build, "afirst", (), {})),
        await sync_reading(lambda: _sync_call(build, "aexists", (), {})),
    )


async def gathered_aget_and_iteration(build: Build, pk: int) -> tuple[Reading, Reading]:
    """`aget(pk=pk)` and an `async for` pass over `build()` at once, as readings (each counted
    inside its own gather child)."""
    got, rows = await asyncio.gather(
        async_reading(lambda: aq(build()).aget(pk=pk)),
        async_reading(lambda: collect(aq(build()))),
    )
    return got, rows


async def sync_aget_and_list(build: Build, pk: int) -> tuple[Reading, Reading]:
    """The sync `get(pk=pk)` and `list()` of `build()`, as snapshots."""
    return (
        await sync_reading(lambda: _sync_call(build, "aget", (), {"pk": pk})),
        await sync_reading(lambda: _sync_call(build, "alist", (), {})),
    )


async def compare_aobjects(model: Any, op: str, **kwargs: Any) -> Pair:
    """`model.objects.<sync op>(**kwargs)` against `await model.aobjects.<op>(**kwargs)`."""
    sync = await sync_reading(lambda: _sync_call(model.objects.all, op, (), kwargs))
    async_ = await async_reading(lambda: getattr(model.aobjects, op)(**kwargs))
    return Pair(sync, async_)


async def compare_chained_aobjects(model: Any, op: str, **filters: Any) -> Pair:
    """`model.objects.filter(**filters)` against `model.aobjects.filter(**filters)`, both read by `op`."""
    sync = await sync_reading(
        lambda: _sync_call(partial(model.objects.filter, **filters), op, (), {})
    )
    async_ = await async_reading(lambda: getattr(model.aobjects.filter(**filters), op)())
    return Pair(sync, async_)


async def compare_manager_method(model: Any, method: str, op: str, *args: Any) -> Pair:
    """`model.objects.<method>(*args)` against `model.aobjects.<method>(*args)`, both read by `op`
    (a manager-only method or an `all()` override goes through the manager on both sides)."""
    sync = await sync_reading(
        lambda: _sync_call(lambda: getattr(model.objects, method)(*args), op, (), {})
    )
    async_ = await async_reading(lambda: getattr(getattr(model.aobjects, method)(*args), op)())
    return Pair(sync, async_)


async def aobjects_statements_of_two_alists(model: Any) -> int:
    """Executor statements of `alist()` called twice on one bound `model.aobjects`."""
    bound = model.aobjects
    with recorded_statements() as log:
        await bound.alist()
        await bound.alist()
    return len(log)


@dataclass(frozen=True)
class GatheredOnOne:
    """`alist()` and `acount()` of one bound object gathered: their readings and statements."""

    readings: tuple[Reading, Reading]
    statements: int


async def gathered_on_one_bound_object(model: Any) -> GatheredOnOne:
    bound = model.aobjects
    with recorded_statements() as log:
        rows, count = await asyncio.gather(  # each reading counted inside its own gather child
            async_reading(bound.alist), async_reading(bound.acount)
        )
    return GatheredOnOne((rows, count), len(log))


async def sync_list_and_count(model: Any) -> tuple[Reading, Reading]:
    """The sync `list()` and `count()` of `model._default_manager.get_queryset()`."""
    build = model._default_manager.get_queryset
    return (
        await sync_reading(lambda: _sync_call(build, "alist", (), {})),
        await sync_reading(lambda: _sync_call(build, "acount", (), {})),
    )


@dataclass(frozen=True)
class ConnectionAttempts:
    """What one read did: calls into Django's sync connect paths, and statements it executed (a
    read that ran no statement would pass the first count for the wrong reason)."""

    sync_connects: int
    statements: int


async def sync_connection_attempts(
    build: Build, op: str, *args: Any, **kwargs: Any
) -> ConnectionAttempts:
    """Calls into Django's sync connect paths and executor statements during one `<op>()` of
    `build()`; an error of the read itself (`DoesNotExist`, a refused `get()`) is not the point
    here and is swallowed, but a configuration error (`ImproperlyConfigured`) is not."""
    with (
        count_sync_connection_attempts() as counter,
        recorded_statements() as log,
        contextlib.suppress(
            ObjectDoesNotExist, MultipleObjectsReturned, NotSupportedError, TypeError
        ),
    ):
        await getattr(aq(build()), op)(*args, **kwargs)
    return ConnectionAttempts(counter.count, len(log))


async def iteration_sync_connection_attempts(build: Build) -> ConnectionAttempts:
    """Calls into Django's sync connect paths and executor statements during one `async for` over
    `build()`."""
    with count_sync_connection_attempts() as counter, recorded_statements() as log:
        await collect(aq(build()))
    return ConnectionAttempts(counter.count, len(log))

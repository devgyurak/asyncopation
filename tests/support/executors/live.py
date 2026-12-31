"""Live executor scenarios on PostgreSQL, MySQL and MariaDB: a real pool and real server sessions,
observed through `tests.support.live_backend` (#7b; PostgreSQL only until then).

Every function only *observes* and returns an outcome; the tests assert. A test's sessions are
countable through the `Sessions` of the `sessions` fixture.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any

import pytest

from asyncopation.drivers.base import PoolStats
from harness.settings import PROXY
from tests.support.aio import wait_until
from tests.support.bare_select import SELECT_1, SELECT_2
from tests.support.executors.ops import in_gather_child, in_taskgroup_child, raised_by
from tests.support.live_backend import (
    SESSIONS_SETTLE_WITHIN,
    Sessions,
    backend_ends,
    backend_id,
    backend_id_after_sleep_sql,
    client_is_open,
    in_open_transaction,
    new_marker,
    pinned_client,
    poll_server,
    series_sql,
    slow_sql,
    statements_running,
    tagged_sessions,
    terminate_backend,
)

ALIAS = "default"
# The pid of `close_while_a_transaction_is_pinned` is read before BEGIN: behind a pooler it names a
# pooled server connection that never ends (the assertion is CLIENT_OWNS_BACKEND, issue #89), so
# do not wait the full bound there.
_ENDS_WITHIN = 1.0 if PROXY is not None else SESSIONS_SETTLE_WITHIN
HUNDRED = series_sql(100)


@asynccontextmanager
async def configured_spy_registry() -> AsyncGenerator[Sessions]:
    """What the `spy` and `sessions` fixtures set up, for a module-scoped fixture: the configured
    backend's real engine behind a spy, `configure()`d, its sessions countable; torn down after.
    A slow scenario (seconds on MySQL/MariaDB) then runs once for all the tests that assert on it.
    """
    from asyncopation.connection import configure
    from tests.support.lifecycle.live import spied_live_engine

    with pytest.MonkeyPatch.context() as monkeypatch, tagged_sessions() as sessions:
        async with spied_live_engine(monkeypatch):
            configure()
            yield sessions


def _executors() -> Any:
    from asyncopation.connection import executor

    return executor


def _registry() -> Any:
    from asyncopation.connection import registry

    return registry


async def _running(marker: str) -> bool:
    return await statements_running(marker) > 0


async def settled_pool(within: float = 5.0) -> PoolStats:
    """Pool counters once nothing is in use or waiting (a discarded connection is replaced)."""

    async def idle() -> bool:
        stats = _registry().pool_stats(ALIAS)
        return stats.in_use == 0 and stats.waiting == 0

    with suppress(TimeoutError):
        await wait_until(idle, within=within)
    return _registry().pool_stats(ALIAS)


async def close_and_count_sessions(sessions: Sessions) -> tuple[BaseException | None, int]:
    """`close()` (it waits for anything still in flight) and the server sessions left after it."""
    from asyncopation.connection import close

    error = await raised_by(close(timeout=3.0))
    return error, await sessions.after_settling()


@dataclass(frozen=True)
class ProxyClients:
    """PgBouncer's client connections tagged with a test's `application_name`."""

    close_error: BaseException | None
    before_close: int
    after_close: int


async def close_and_count_proxy_clients(app_name: str) -> ProxyClients:
    """PgBouncer's client connections of `app_name` before `close()` and left after it (issue
    #89: behind a transaction pooler the server sessions are the proxy's, the clients are ours).
    The count before shows the tag reached PgBouncer, so 0 after is not vacuous."""
    from asyncopation.connection import close
    from tests.support.proxy import clients_named

    before = await clients_named(app_name)
    error = await raised_by(close(timeout=3.0))
    return ProxyClients(error, before, await proxy_clients_after_settling(app_name))


async def proxy_clients_after_settling(app_name: str) -> int:
    from tests.support.proxy import clients_named_after_settling

    return await clients_named_after_settling(app_name)


# --------------------------------------------------------------------------- concurrency
@dataclass(frozen=True)
class Gathered:
    backends: int


async def gather_sleeping_queries(count: int, seconds: float) -> Gathered:
    """`count` borrowed queries that each sleep `seconds`, gathered: how many sessions served them."""
    executor = _executors().BorrowedExecutor(ALIAS)
    sql = backend_id_after_sleep_sql(seconds)
    results = await asyncio.gather(*[executor.fetch_all(sql, None) for _ in range(count)])
    return Gathered(len({rows[0][0] for rows in results}))


@dataclass(frozen=True)
class Overlap:
    active_on_server: int
    all_cancelled: bool
    in_flight: int
    pool: PoolStats


async def observe_gathered_queries_on_the_server(count: int) -> Overlap:
    """`count` gathered borrowed queries, each carrying one marker in its text: wait until the
    server shows all of them running at the same time (then cancel them)."""
    marker = new_marker()
    executor = _executors().BorrowedExecutor(ALIAS)
    gathered = asyncio.gather(*[executor.fetch_all(slow_sql(marker), None) for _ in range(count)])
    seen: list[int] = []

    async def all_active() -> bool:
        seen.append(await statements_running(marker))
        return seen[-1] == count

    await raised_by(poll_server(all_active))  # a timeout shows up as the last count seen
    gathered.cancel()
    outcomes = await asyncio.gather(gathered, return_exceptions=True)
    pool = await settled_pool()
    cancelled = isinstance(outcomes[0], asyncio.CancelledError)
    return Overlap(seen[-1], cancelled, _registry().in_flight(ALIAS), pool)


async def pinned_backends(statements: int) -> list[int]:
    """The server session seen by each of `statements` statements of one pin."""
    async with _executors().pin(ALIAS) as ex:
        return [await backend_id(ex) for _ in range(statements)]


async def pinned_clients(statements: int) -> bool:
    """Whether every one of `statements` statements of one pin ran on the client connection the pin
    started with, still open: what the pin owns behind a pooler, where a backend id is the
    proxy's choice (issue #89)."""
    async with _executors().pin(ALIAS) as ex:
        client = pinned_client(ex)
        same: list[bool] = []
        for _ in range(statements):
            await backend_id(ex)
            same.append(pinned_client(ex) is client and client_is_open(client))
        return all(same)


@dataclass(frozen=True)
class CancelledPin:
    cancelled: bool
    in_flight: int
    pool: PoolStats
    broken: bool


async def cancel_pin_mid_statement() -> CancelledPin:
    """Cancel the owner of an autocommit pin while a slow statement runs on the server."""
    marker = new_marker()
    seen: list[Any] = []

    async def worker() -> None:
        async with _executors().pin(ALIAS) as ex:
            seen.append(ex)
            await ex.fetch_all(slow_sql(marker), None)

    task = asyncio.create_task(worker())
    await poll_server(lambda: _running(marker))
    task.cancel()
    await asyncio.wait([task])
    pool = await settled_pool()
    return CancelledPin(task.cancelled(), _registry().in_flight(ALIAS), pool, seen[0].broken)


# --------------------------------------------------------------------------- owner rule
@dataclass(frozen=True)
class ChildInPin:
    error: BaseException | None
    in_transaction_before: bool
    rollback_error: BaseException | None
    in_transaction_after: bool
    broken: bool
    pid_stable: bool
    client_stable: bool = False
    """The pin ends on the client connection it started with, still open (issue #89)."""


async def child_queries_inside_transaction(*, taskgroup: bool) -> ChildInPin:
    """A gather (or TaskGroup) child runs a query on the pin of an open transaction; then the owner
    rolls back."""
    run = in_taskgroup_child if taskgroup else in_gather_child
    async with _executors().pin(ALIAS) as ex:
        client = pinned_client(ex)
        pid = await backend_id(ex)
        await ex.begin()
        await ex.fetch_all(SELECT_1, None)
        error = await raised_by(run(ex.fetch_all(SELECT_2, None)))
        inside = await in_open_transaction(ex)
        rollback_error = await raised_by(ex.rollback())
        after = await in_open_transaction(ex)
        pid_stable = pid == await backend_id(ex)
        client_stable = pinned_client(ex) is client and client_is_open(client)
        return ChildInPin(
            error, inside, rollback_error, after, ex.broken, pid_stable, client_stable
        )


async def savepoint_from_taskgroup_child() -> BaseException | None:
    async with _executors().pin(ALIAS) as ex:
        await ex.begin()
        error = await raised_by(in_taskgroup_child(ex.savepoint("sp")))
        await ex.rollback()
    return error


async def create_task_child_after_exit() -> BaseException | None:
    """A task created inside the block queries after the block exited."""
    release = asyncio.Event()

    async def late() -> None:
        await release.wait()
        await _executors().current_executor(ALIAS).fetch_all(SELECT_1, None)

    async with _executors().pin(ALIAS):
        task = asyncio.create_task(late())
    release.set()
    return await raised_by(task)


# --------------------------------------------------------------------------- broken transaction
@dataclass(frozen=True)
class BrokenByDeadline:
    timed_out: bool
    broken: bool
    next_error: BaseException | None
    rollback_error: BaseException | None
    backend_ended: bool
    pool: PoolStats
    in_flight: int


async def _slow_statement(executor: Any, *, stream: bool) -> None:
    """A statement that keeps the server busy: a plain query, or the first read of a stream."""
    if stream:
        async with executor.stream(slow_sql(), None, 1) as chunks:
            await anext(chunks)
    else:
        await executor.fetch_all(slow_sql(), None)


async def deadline_inside_transaction(*, stream: bool = False) -> BrokenByDeadline:
    """A statement (or the first read of a stream) of an open transaction hits a deadline."""
    timed_out = False
    async with _executors().pin(ALIAS) as ex:
        await ex.begin()
        pid = await backend_id(ex)  # inside the transaction: its server, also behind a pooler
        try:
            async with asyncio.timeout(0.5):
                await _slow_statement(ex, stream=stream)
        except TimeoutError:
            timed_out = True
        broken = ex.broken
        next_error = await raised_by(ex.fetch_all(SELECT_1, None))
        rollback_error = await raised_by(ex.rollback())
    ended = await backend_ends(pid)
    pool = await settled_pool()
    return BrokenByDeadline(
        timed_out, broken, next_error, rollback_error, ended, pool, _registry().in_flight(ALIAS)
    )


@dataclass(frozen=True)
class OutsideTransaction:
    timed_out: bool
    next_error: BaseException | None
    broken: bool


async def deadline_outside_transaction() -> OutsideTransaction:
    """The same deadline without `begin()`: the next statement of the pin and its broken flag."""
    timed_out = False
    async with _executors().pin(ALIAS) as ex:
        try:
            async with asyncio.timeout(0.5):
                await ex.fetch_all(slow_sql(), None)
        except TimeoutError:
            timed_out = True
        next_error = await raised_by(ex.fetch_all(SELECT_1, None))
        return OutsideTransaction(timed_out, next_error, ex.broken)


# --------------------------------------------------------------------------- streams
@dataclass(frozen=True)
class PinnedStreamBreak:
    first_chunk: list[Any]
    read_after_block: BaseException | None
    read_after_pin: BaseException | None
    in_flight: int
    pool: PoolStats


async def break_out_of_a_pinned_stream() -> PinnedStreamBreak:
    """Read one chunk of a stream inside a transaction and leave it; read again later."""
    async with _executors().pin(ALIAS) as ex:
        await ex.begin()
        async with ex.stream(HUNDRED, None, 2) as chunks:
            first = await anext(chunks)
        after_block = await raised_by(anext(chunks))
        await ex.rollback()
    after_pin = await raised_by(anext(chunks))
    pool = await settled_pool()
    return PinnedStreamBreak(first, after_block, after_pin, _registry().in_flight(ALIAS), pool)


async def leave_pin_with_open_stream() -> tuple[BaseException | None, int, PoolStats]:
    """Leave the pin block while a stream is still open: (read error, in_flight, settled pool)."""
    pin_cm = _executors().pin(ALIAS)
    ex = await pin_cm.__aenter__()
    manager = ex.stream(HUNDRED, None, 2)
    chunks = await manager.__aenter__()
    await anext(chunks)
    await pin_cm.__aexit__(None, None, None)
    read_error = await raised_by(anext(chunks))
    await manager.__aexit__(None, None, None)
    pool = await settled_pool()
    return read_error, _registry().in_flight(ALIAS), pool


# --------------------------------------------------------------------------- pool waiters (6a)
@dataclass(frozen=True)
class Waiter:
    cancelled: bool
    in_flight_after_cancel: int
    pool: PoolStats
    in_flight: int
    fresh_rows: list[Any]


async def _hold_the_only_connection() -> tuple[Any, Any]:
    manager = _executors().BorrowedExecutor(ALIAS).stream(HUNDRED, None, 2)
    chunks = await manager.__aenter__()
    await anext(chunks)
    return manager, chunks


async def _one_waiter() -> bool:
    return _registry().pool_stats(ALIAS).waiting == 1


async def _settled_outcome(waiter: asyncio.Task[Any], in_flight_after_cancel: int) -> Waiter:
    pool = await settled_pool()
    fresh = await _executors().BorrowedExecutor(ALIAS).fetch_all(SELECT_1, None)
    return Waiter(
        waiter.cancelled(),
        in_flight_after_cancel,
        pool,
        _registry().in_flight(ALIAS),
        fresh,
    )


async def cancel_while_waiting_for_a_connection() -> Waiter:
    """The pool (size 1) is held by a stream; a waiting borrower is cancelled in `getconn`."""
    holder, _chunks = await _hold_the_only_connection()
    waiter = asyncio.create_task(_executors().BorrowedExecutor(ALIAS).fetch_all(SELECT_1, None))
    await wait_until(_one_waiter)
    waiter.cancel()
    await asyncio.wait([waiter])
    state = _registry().in_flight(ALIAS)
    await holder.__aexit__(None, None, None)
    return await _settled_outcome(waiter, state)


async def cancel_a_pin_waiting_for_a_connection() -> Waiter:
    """The pool (size 1) is held by a stream; a task entering `pin` waits in `getconn` and is
    cancelled there (its unit has started already)."""

    async def enter_pin() -> None:
        async with _executors().pin(ALIAS):
            pass

    holder, _chunks = await _hold_the_only_connection()
    waiter = asyncio.create_task(enter_pin())
    await wait_until(_one_waiter)
    waiter.cancel()
    await asyncio.wait([waiter])
    state = _registry().in_flight(ALIAS)
    await holder.__aexit__(None, None, None)
    return await _settled_outcome(waiter, state)


async def cancel_racing_the_release(delay: float, *, cancel_first: bool) -> Waiter:
    """Release the connection a borrower waits for and cancel that borrower at about the same
    moment (`delay` seconds apart, or the cancel first)."""
    holder, _chunks = await _hold_the_only_connection()
    waiter = asyncio.create_task(_executors().BorrowedExecutor(ALIAS).fetch_all(SELECT_1, None))
    await wait_until(_one_waiter)
    if cancel_first:
        waiter.cancel()
        await holder.__aexit__(None, None, None)
    else:
        await holder.__aexit__(None, None, None)
        await asyncio.sleep(delay)
        waiter.cancel()
    await asyncio.wait([waiter])
    return await _settled_outcome(waiter, _registry().in_flight(ALIAS))


# --------------------------------------------------------------------------- lost backends
@dataclass(frozen=True)
class TerminatedBackend:
    terminated: bool
    next_error: BaseException | None
    broken: bool
    rollback_error: BaseException | None
    exit_error: BaseException | None
    in_flight: int
    pool: PoolStats
    second_error: BaseException | None = None
    """The error of one more statement after the first (`next_error`) one."""
    broken_after_second: bool = False


async def terminate_pinned_backend(*, second_statement: bool = False) -> TerminatedBackend:
    """End the server session of a pin inside a transaction from the admin connection
    (`pg_terminate_backend` / `KILL`): what the next statement (and, with `second_statement`, one
    more), `rollback()` and the pin exit do. The session id is read before `begin()` sends BEGIN
    (deliberately: behind PgBouncer that is the lost-idle-backend case, issue #89)."""
    seen: dict[str, Any] = {}

    async def block() -> None:
        async with _executors().pin(ALIAS) as ex:
            pid = await backend_id(ex)
            await ex.begin()
            seen["terminated"] = await terminate_backend(pid)
            seen["next_error"] = await raised_by(ex.fetch_all(SELECT_1, None))
            seen["broken"] = ex.broken
            seen["second_error"] = None
            if second_statement:
                seen["second_error"] = await raised_by(ex.fetch_all(SELECT_1, None))
            seen["broken_after_second"] = ex.broken
            seen["rollback_error"] = await raised_by(ex.rollback())

    exit_error = await raised_by(block())
    if "rollback_error" not in seen:  # the scenario itself failed before its cleanup
        raise RuntimeError("terminate_pinned_backend did not run through") from exit_error
    pool = await settled_pool()
    return TerminatedBackend(
        seen["terminated"],
        seen["next_error"],
        seen["broken"],
        seen["rollback_error"],
        exit_error,
        _registry().in_flight(ALIAS),
        pool,
        seen["second_error"],
        seen["broken_after_second"],
    )


@dataclass(frozen=True)
class CloseUnderPin:
    close_error: BaseException | None
    statement_error: BaseException | None
    exit_error: BaseException | None
    backend_ended: bool
    in_flight: int
    pool: PoolStats
    sessions: int
    proxy_clients_before_close: int = 0
    """PgBouncer's client connections of the test's `application_name` while the pin is open,
    right before `close()` (counted only with `count_proxy_clients`, 0 otherwise): shows the tag
    reached PgBouncer (issue #89)."""


async def close_while_a_transaction_is_pinned(
    give_up_after: float, sessions: Sessions, *, count_proxy_clients: bool = False
) -> CloseUnderPin:
    """`close(timeout=give_up_after)` gives up on a pin whose transaction is open; then the owner
    runs a statement and leaves the block. `sessions` counts the server sessions of the test that
    are left after that."""
    from asyncopation.connection import close

    pin_cm = _executors().pin(ALIAS)
    ex = await pin_cm.__aenter__()
    pid = await backend_id(ex)
    await ex.begin()
    before = await _proxy_clients_named(sessions) if count_proxy_clients else 0
    close_error = await raised_by(close(timeout=give_up_after))
    statement_error = await raised_by(ex.fetch_all(SELECT_1, None))
    exit_error = await raised_by(pin_cm.__aexit__(None, None, None))
    ended = await backend_ends(pid, within=_ENDS_WITHIN)
    return CloseUnderPin(
        close_error,
        statement_error,
        exit_error,
        ended,
        _registry().in_flight(ALIAS),
        _registry().pool_stats(ALIAS),
        await sessions.after_settling(),
        before,
    )


async def _proxy_clients_named(sessions: Sessions) -> int:
    """PgBouncer's client connections tagged with the test's `application_name` (PostgreSQL)."""
    from tests.support.proxy import clients_named

    return await clients_named(sessions.application_name or "")

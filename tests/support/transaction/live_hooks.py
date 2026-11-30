"""Commit hooks and concurrent use on PostgreSQL (ADR-0011 Decisions 5 and 10): robust failures
are logged on ``django.db.backends.base`` with Django's messages, a non-robust failure propagates
from the block with the rows committed and drops the remaining hooks, ``on_commit`` inside a hook
runs at once, a hook that queries borrows a connection; one shared instance serves N concurrent
tasks and nests in one task; N concurrent calls of one decorated coroutine function use N
connections.

Every function only *observes* and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from functools import partial
from typing import Any

from tests.support.executors.ops import raised_by
from tests.support.hooks.events import Recorder
from tests.support.transaction.live_sql import (
    ALIAS,
    PoolSnapshot,
    backend_pid,
    baseline_snapshot,
    committed_names,
    current,
    insert,
    observed_controls,
    settled_snapshot,
    visible_names,
)

HOOK_LOGGER = "django.db.backends.base"


class HookError(Exception):
    """The error a failing commit hook raises."""


def failing_hook() -> None:
    raise HookError("hook failed")


async def failing_async_hook() -> None:
    raise HookError("hook failed")


FAILING_HOOKS = {"sync": failing_hook, "async": failing_async_hook}


def hook_messages(records: list[logging.LogRecord]) -> list[str]:
    """The messages logged on Django's hook logger (``caplog.records``)."""
    return [record.getMessage() for record in records if record.name == HOOK_LOGGER]


@dataclass(frozen=True)
class HookRun:
    block_error: BaseException | None
    ran: list[str]
    rows: list[str]


async def robust_failure_in_block(table: str, kind: str) -> HookRun:
    """A robust failing hook between two others; the block commits."""
    from asyncopation import async_atomic, on_commit

    ran: list[str] = []

    async def run() -> None:
        async with async_atomic():
            await insert("a", table)
            await on_commit(partial(ran.append, "before"))
            await on_commit(FAILING_HOOKS[kind], robust=True)
            await on_commit(partial(ran.append, "after"))

    block_error = await raised_by(run())
    return HookRun(block_error, ran, await committed_names(table))


async def robust_failure_outside_block(kind: str) -> BaseException | None:
    """``on_commit(failing, robust=True)`` with no block: runs at once, the failure is logged."""
    from asyncopation import on_commit

    return await raised_by(on_commit(FAILING_HOOKS[kind], robust=True))


async def non_robust_failure_in_block(table: str, kind: str) -> HookRun:
    """A non-robust failing hook between two others: the failure leaves the block after the
    COMMIT; the hook after it never runs."""
    from asyncopation import async_atomic, on_commit

    ran: list[str] = []

    async def run() -> None:
        async with async_atomic():
            await insert("a", table)
            await on_commit(partial(ran.append, "before"))
            await on_commit(FAILING_HOOKS[kind])
            await on_commit(partial(ran.append, "after"))

    block_error = await raised_by(run())
    return HookRun(block_error, ran, await committed_names(table))


async def on_commit_inside_a_hook(table: str) -> HookRun:
    """A hook registers another hook: it runs at once (no transaction is open any more), before
    the hooks registered after the first one."""
    from asyncopation import async_atomic, on_commit

    ran: list[str] = []

    async def registering_hook() -> None:
        ran.append("first")
        await on_commit(partial(ran.append, "inner"))
        ran.append("first-done")

    async def run() -> None:
        async with async_atomic():
            await insert("a", table)
            await on_commit(registering_hook)
            await on_commit(partial(ran.append, "second"))

    block_error = await raised_by(run())
    return HookRun(block_error, ran, await committed_names(table))


@dataclass(frozen=True)
class QueryingHook:
    block_error: BaseException | None
    pinned: bool | None
    seen: list[str] | None
    hook_error: BaseException | None


async def hook_that_queries(table: str) -> QueryingHook:
    """A hook reads the table: it runs on a borrowed connection and sees the committed row."""
    from asyncopation import async_atomic, on_commit

    seen: dict[str, Any] = {"pinned": None, "rows": None, "error": None}

    async def reading_hook() -> None:
        seen["pinned"] = current().pinned
        try:
            seen["rows"] = await visible_names(table)
        except Exception as exc:
            seen["error"] = exc

    async def run() -> None:
        async with async_atomic():
            await insert("a", table)
            await on_commit(reading_hook)

    block_error = await raised_by(run())
    return QueryingHook(block_error, seen["pinned"], seen["rows"], seen["error"])


# --------------------------------------------------------------------------- concurrency
@dataclass(frozen=True)
class Concurrent:
    errors: list[str | None]
    pids: list[int | None]
    ran: list[str]
    rows: list[str]
    peak_in_use: int
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot


async def _gathered(
    count: int, one: Any, ran: list[str], table: str, baseline: PoolSnapshot
) -> Concurrent:
    from asyncopation.connection import registry

    peak = [0]
    barrier = asyncio.Barrier(count)

    async def inside(index: int) -> int:
        await insert(f"t{index}", table)
        pid = await backend_pid()
        peak[0] = max(peak[0], registry.pool_stats(ALIAS).in_use)
        await asyncio.wait_for(barrier.wait(), timeout=10)  # all blocks are open at once
        return pid

    outcomes = await asyncio.gather(
        *(one(index, inside) for index in range(count)), return_exceptions=True
    )
    errors = [None if isinstance(o, int) else type(o).__name__ for o in outcomes]
    pids = [o if isinstance(o, int) else None for o in outcomes]
    return Concurrent(
        errors,
        pids,
        sorted(ran),
        await committed_names(table),
        peak[0],
        baseline,
        await settled_snapshot(baseline),
    )


async def shared_instance_in_concurrent_tasks(table: str, count: int) -> Concurrent:
    """One ``async_atomic()`` instance (as a module-level one would be) entered by ``count``
    concurrent tasks; each writes, registers a hook and waits until all blocks are open."""
    from asyncopation import async_atomic, on_commit

    baseline = await baseline_snapshot()
    shared = async_atomic()
    ran: list[str] = []

    async def one(index: int, inside: Any) -> int:
        async with shared:
            pid = await inside(index)
            await on_commit(partial(ran.append, f"t{index}"))
        return pid

    return await _gathered(count, one, ran, table, baseline)


async def decorated_function_in_concurrent_tasks(table: str, count: int) -> Concurrent:
    """``count`` concurrent calls of one ``@async_atomic``-decorated coroutine function."""
    from asyncopation import async_atomic, on_commit

    baseline = await baseline_snapshot()
    ran: list[str] = []

    @async_atomic
    async def one(index: int, inside: Any) -> int:
        pid = await inside(index)
        await on_commit(partial(ran.append, f"t{index}"))
        return pid

    return await _gathered(count, one, ran, table, baseline)


@dataclass(frozen=True)
class Reused:
    block_error: BaseException | None
    controls: list[str]
    rows: list[str]


async def shared_instance_nested_in_one_task(table: str) -> Reused:
    """The same instance entered again inside itself in one task: a savepoint."""
    from asyncopation import async_atomic, observe

    shared = async_atomic()
    recorder = Recorder()

    async def run() -> None:
        async with shared:
            await insert("a", table)
            async with shared:
                await insert("b", table)

    with observe(recorder):
        block_error = await raised_by(run())
    return Reused(block_error, observed_controls(recorder), await committed_names(table))

"""Async helpers that replace control flow in test modules."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterable, Awaitable, Callable, Sequence
from typing import Any


async def collect[T](iterable: AsyncIterable[T]) -> list[T]:
    """Drain an async iterator (replaces `[x async for x in it]` in tests)."""
    return [item async for item in iterable]


async def wait_until(
    predicate: Callable[[], Awaitable[bool]], *, within: float = 5.0, interval: float = 0.05
) -> None:
    """Poll an async predicate until it is true (replaces sleeps in tests)."""
    async with asyncio.timeout(within):
        while not await predicate():  # noqa: ASYNC110 - polling external state (DB/HTTP)
            await asyncio.sleep(interval)


async def wait_while_running(
    task: asyncio.Future[Any],
    predicate: Callable[[], Awaitable[bool]],
    *,
    within: float = 5.0,
    poll: Callable[..., Awaitable[None]] | None = None,
) -> None:
    """`wait_until` the predicate holds while `task` runs. If the task ends before the predicate
    held, its error is raised here (a worker that failed before reaching the awaited state must
    not turn into a bare timeout). A worker that ends right after reaching the state is fine, also
    when the predicate takes time to answer (a server poll): whether the task ended is read before
    the predicate is asked, so its answer is never older than the end it is weighed against.
    `poll` replaces `wait_until`, e.g. with a poller that keeps one admin connection."""
    reached: list[bool] = [False]

    async def reached_or_ended() -> bool:
        ended = task.done()  # before the predicate: its answer may describe a later moment
        reached[0] = await predicate()
        return reached[0] or ended

    await (poll or wait_until)(reached_or_ended, within=within)
    if not reached[0]:
        task.result()  # the worker's own error (or CancelledError)
        raise AssertionError("the task ended before the awaited state was reached")


async def stop_all(children: Sequence[asyncio.Future[Any]]) -> None:
    """Cancel every child still running and wait for all of them (a finished gather cannot)."""
    for child in children:
        child.cancel()
    await asyncio.gather(*children, return_exceptions=True)


async def gather_or_stop_all(
    children: Sequence[asyncio.Future[Any]], *, within: float
) -> list[Any]:
    """The children's results; if one fails (or `within` seconds pass) the rest are cancelled and
    awaited before the error propagates, so no task (and nothing it borrowed) outlives the call.
    `asyncio.gather` alone leaves the other children running."""
    try:
        async with asyncio.timeout(within):
            return await asyncio.gather(*children)
    except BaseException:
        await stop_all(children)
        raise


async def yield_to_the_loop(steps: int = 3) -> None:
    """Let the other ready tasks run for `steps` loop iterations. A task woken by `cancel()` runs
    to its next suspension point in the first one, so a scenario can then rely on where it waits
    without a timer race."""
    for _ in range(steps):
        await asyncio.sleep(0)


async def swallow_a_cancellation() -> None:
    """Cancel the current task and swallow the `CancelledError` without `uncancel()`: the task
    stays `cancelling()` for the rest of its life (what a careless `except CancelledError: pass`
    leaves behind)."""
    task = asyncio.current_task()
    assert task is not None
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.sleep(1)

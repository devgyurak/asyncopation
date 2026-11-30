"""Async helpers that replace control flow in test modules."""

from __future__ import annotations

import asyncio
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

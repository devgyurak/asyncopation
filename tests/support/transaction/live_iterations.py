"""Where the connection of an ``aiterator()`` goes (ADR-0001 Decision 7), on a pool of one connection:
a loop whose own queries need a second one, a loop left without ``aclosing``, and an iteration that
outlives a nested block. Every function only observes and returns an outcome; the tests assert."""

from __future__ import annotations

import asyncio
import contextlib
import gc
from dataclasses import dataclass
from typing import Any

from asyncopation import aq
from asyncopation.transaction import async_atomic
from harness.catalog.models import Book
from tests.support.executors.ops import raised_by
from tests.support.transaction.live_sql import (
    PoolSnapshot,
    baseline_snapshot,
    settled_snapshot,
)


def _books(*lookups: str) -> Any:
    return aq(Book.objects.order_by("pk").prefetch_related(*lookups))


@dataclass(frozen=True)
class Starved:
    error: BaseException | None
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot


async def prefetch_without_a_second_connection() -> Starved:
    """The prefetch of the first chunk, while the stream holds the pool's only connection."""
    baseline = await baseline_snapshot()

    async def read() -> None:
        async with contextlib.aclosing(_books("author").aiterator(chunk_size=2)) as rows:
            await anext(rows)

    error = await raised_by(read())
    return Starved(error, baseline, await settled_snapshot(baseline))


@dataclass(frozen=True)
class LeftOpen:
    loop_errors: list[dict[str, Any]]
    count: int
    """What the next query on the pool's only connection counted."""
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot


async def left_without_aclosing() -> LeftOpen:
    """``async for ... break`` over an ``aiterator()`` nobody closes: the event loop's finalizer does."""
    baseline = await baseline_snapshot()
    loop = asyncio.get_running_loop()
    errors: list[dict[str, Any]] = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: errors.append(context))
    try:

        async def leave() -> None:
            async for _book in _books().aiterator(chunk_size=2):
                break

        await leave()
        gc.collect()
        after = await settled_snapshot(baseline)
        count = await _books().acount()
        return LeftOpen(errors, count, baseline, after)
    finally:
        loop.set_exception_handler(previous)


async def read_on_after_a_nested_block(*lookups: str, rolled_back: bool) -> tuple[int, str]:
    """An ``aiterator()`` started in a nested block that ends (its savepoint released or rolled back),
    read to the end in the outer one: (rows read, the error that ended it)."""
    rows = _books(*lookups).aiterator(chunk_size=2)
    count = 0
    async with async_atomic(), contextlib.aclosing(rows):
        with contextlib.suppress(_RollBack):
            async with async_atomic():
                await anext(rows)
                count += 1
                if rolled_back:
                    raise _RollBack
        try:
            async for _book in rows:
                count += 1
        except Exception as exc:
            return count, type(exc).__name__
    return count, "none"


class _RollBack(Exception):
    pass


async def number_of_books() -> int:
    return await _books().acount()

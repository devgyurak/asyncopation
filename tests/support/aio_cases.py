"""Plain-coroutine cases for `tests.support.aio.gather_or_stop_all` (no database)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from tests.support.aio import gather_or_stop_all


@dataclass(frozen=True)
class GatherOutcome:
    error: str | None  # the class name of what `gather_or_stop_all` raised
    cancelled: int  # children that ended cancelled
    done: int  # children finished (cancelled or not) when the call returned


async def _fail_soon() -> None:
    await asyncio.sleep(0)
    raise ValueError("boom")


async def _outcome(children: Sequence[asyncio.Future[Any]], within: float) -> GatherOutcome:
    error: str | None = None
    try:
        await gather_or_stop_all(children, within=within)
    except Exception as exc:
        error = type(exc).__name__
    return GatherOutcome(
        error,
        sum(child.cancelled() for child in children),
        sum(child.done() for child in children),
    )


async def gather_with_one_failing() -> GatherOutcome:
    """Two children waiting on an event that never fires, and one that fails at once."""
    never = asyncio.Event()
    children = [
        asyncio.ensure_future(never.wait()),
        asyncio.ensure_future(never.wait()),
        asyncio.ensure_future(_fail_soon()),
    ]
    return await _outcome(children, within=5.0)


async def gather_past_the_bound() -> GatherOutcome:
    """Three children that never finish, under a short bound."""
    never = asyncio.Event()
    children = [asyncio.ensure_future(never.wait()) for _ in range(3)]
    return await _outcome(children, within=0.05)


async def gather_three_results() -> list[Any]:
    """Three children that finish: their results, in order."""
    children = [asyncio.ensure_future(asyncio.sleep(0, result=n)) for n in (1, 2, 3)]
    return await gather_or_stop_all(children, within=1.0)


async def wait_for_a_worker(worker: str) -> str | None:
    """`wait_while_running` for an event the worker sets: `"sets"` sets it and keeps running,
    `"sets-then-returns"` sets it and returns at once, `"fails"` raises `RuntimeError` first,
    `"returns"` returns without setting it. The name of what
    `wait_while_running` raised, or None."""
    from tests.support.aio import wait_while_running

    reached = asyncio.Event()

    async def run() -> None:
        if worker == "fails":
            raise RuntimeError("the worker failed")
        if worker in ("sets", "sets-then-returns"):
            reached.set()
        if worker == "sets":
            await asyncio.Event().wait()

    async def is_reached() -> bool:
        return reached.is_set()

    task = asyncio.ensure_future(run())
    try:
        await wait_while_running(task, is_reached, within=2.0)
    except Exception as exc:
        return type(exc).__name__
    finally:
        task.cancel()
        await asyncio.wait([task])
    return None

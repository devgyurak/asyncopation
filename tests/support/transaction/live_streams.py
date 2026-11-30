"""Streams left open inside ``async_atomic`` blocks (ADR-0011 Decision 3): the drive loop closes
them before RELEASE SAVEPOINT / COMMIT, so the block commits; reading such a stream afterwards
raises; ``on_commit`` is accepted while a stream is open (the owner check, not the busy check).

Every function only *observes* and returns an outcome; the tests assert.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import Any

from tests.support.executors.ops import raised_by
from tests.support.hooks.events import Recorder
from tests.support.transaction.live_sql import (
    PoolSnapshot,
    baseline_snapshot,
    committed_names,
    current,
    insert,
    observed_controls,
    select_sql,
    settled_snapshot,
)


async def _open_stream(table: str) -> tuple[Any, Any, Any]:
    """Enter a stream by hand and read its first chunk; the caller never closes it."""
    manager = current().stream(select_sql(table), None, 1)
    chunks = await manager.__aenter__()
    first = await anext(chunks)
    return manager, chunks, first


async def _next_chunk(chunks: Any) -> Any:
    """``anext(chunks)`` as a coroutine, so a missing stream fails inside ``raised_by`` too."""
    return await anext(chunks)


@dataclass(frozen=True)
class StreamAtExit:
    first_chunk: Any
    block_error: BaseException | None
    read_after: BaseException | None
    rows: list[str]
    controls: list[str]
    pool_before: PoolSnapshot
    pool_after: PoolSnapshot


async def stream_open_at_exit(table: str, *, level: str) -> StreamAtExit:
    """Leave a stream open when a block exits normally: ``level`` is ``"outermost"``,
    ``"nested"`` (a nested block with a savepoint) or ``"nested-nosp"`` (``savepoint=False``)."""
    from asyncopation import async_atomic, observe

    baseline = await baseline_snapshot()
    recorder = Recorder()
    seen: dict[str, Any] = {"chunks": None, "first": None}

    async def open_and_leave() -> None:
        await insert("b", table)
        _manager, seen["chunks"], seen["first"] = await _open_stream(table)

    async def run() -> None:
        async with async_atomic():
            await insert("a", table)
            if level == "outermost":
                await open_and_leave()
            else:
                async with async_atomic(savepoint=level == "nested"):
                    await open_and_leave()

    with observe(recorder):
        block_error = await raised_by(run())
    read_after = await raised_by(_next_chunk(seen["chunks"]))
    return StreamAtExit(
        seen["first"],
        block_error,
        read_after,
        await committed_names(table),
        observed_controls(recorder),
        baseline,
        await settled_snapshot(baseline),
    )


@dataclass(frozen=True)
class HookWhileStreaming:
    hook_error: BaseException | None
    block_error: BaseException | None
    ran: list[str]
    rows: list[str]


async def on_commit_while_stream_open(table: str) -> HookWhileStreaming:
    """``await on_commit(...)`` between two chunks of an open stream, then the block commits."""
    from asyncopation import async_atomic, on_commit

    ran: list[str] = []
    seen: dict[str, Any] = {"hook_error": None}

    async def run() -> None:
        async with async_atomic():
            await insert("a", table)
            await insert("b", table)
            async with current().stream(select_sql(table), None, 1) as chunks:
                await anext(chunks)
                seen["hook_error"] = await raised_by(on_commit(partial(ran.append, "hook")))
                await anext(chunks)

    block_error = await raised_by(run())
    return HookWhileStreaming(seen["hook_error"], block_error, ran, await committed_names(table))

"""Work inside an ``async_atomic`` block stays in its task (ADR-0011 Consequences, ADR-0001):
a ``gather`` child's query, nested block and ``on_commit`` raise ``ConcurrentQueryError``; a
child's ``on_commit`` after the block exited raises too; an ``aobjects`` read inside the block
sees the block's own uncommitted raw-SQL write.

Every function only *observes* and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from harness.catalog.models import Tag
from tests.support.executors.ops import in_gather_child, raised_by
from tests.support.seeded import in_sync
from tests.support.transaction.live_sql import ScenarioError, committed_names, current, insert


def _noop() -> None:
    return None


async def _nested_block() -> None:
    from asyncopation import async_atomic

    async with async_atomic():
        pass


async def _hook() -> None:
    from asyncopation import on_commit

    await on_commit(_noop)


def _child_work(kind: str, table: str) -> Callable[[], Coroutine[Any, Any, Any]]:
    return {
        "query": lambda: insert("child", table),
        "nested-block": _nested_block,
        "on-commit": _hook,
    }[kind]


CHILD_WORK = ["query", "nested-block", "on-commit"]


@dataclass(frozen=True)
class ChildInBlock:
    child_error: BaseException | None
    block_error: BaseException | None
    rows: list[str]


async def gather_child_inside_block(kind: str, table: str) -> ChildInBlock:
    """A ``gather`` child does ``kind`` inside an open block; the owner then commits its own
    write."""
    from asyncopation import async_atomic

    seen: dict[str, Any] = {"child_error": None}

    async def run() -> None:
        async with async_atomic():
            await insert("owner", table)
            seen["child_error"] = await raised_by(in_gather_child(_child_work(kind, table)()))

    block_error = await raised_by(run())
    return ChildInBlock(seen["child_error"], block_error, await committed_names(table))


async def child_on_commit_after_exit() -> BaseException | None:
    """A task created inside the block calls ``on_commit`` after the block exited (its context
    still holds the closed pinned executor)."""
    from asyncopation import async_atomic, on_commit

    release = asyncio.Event()

    async def late() -> None:
        await release.wait()
        await on_commit(_noop)

    seen: dict[str, Any] = {"task": None}

    async def run() -> None:
        async with async_atomic():
            seen["task"] = asyncio.create_task(late())

    block_error = await raised_by(run())
    release.set()
    task = seen["task"]
    if task is None:
        return block_error
    return await raised_by(task)


@dataclass(frozen=True)
class OwnWrite:
    seen_inside: int | None
    seen_outside_during: int | None
    block_error: BaseException | None
    committed_after: int


def _tag_count(name: str) -> int:
    return Tag.objects.filter(name=name).count()


async def aobjects_read_sees_own_write() -> OwnWrite:
    """A raw-SQL insert into the harness ``Tag`` table inside a block, read back through
    ``Tag.aobjects`` inside the same block (and by another session meanwhile); the block then
    fails, so nothing stays committed."""
    from asyncopation import async_atomic

    name = f"tx-own-write-{uuid.uuid4().hex[:8]}"
    table = Tag._meta.db_table
    seen: dict[str, Any] = {"inside": None, "outside": None}

    async def run() -> None:
        async with async_atomic():
            await current().execute(f"INSERT INTO {table} (name) VALUES (%s)", (name,))
            seen["inside"] = await Tag.aobjects.filter(name=name).acount()
            seen["outside"] = await in_sync(lambda: _tag_count(name))
            raise ScenarioError("roll the write back")

    block_error = await raised_by(run())
    return OwnWrite(
        seen["inside"], seen["outside"], block_error, await in_sync(lambda: _tag_count(name))
    )

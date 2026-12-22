"""A scoped registration in a Context that coroutines share (#97): a sibling task runs a writer
(``tests.support.executors.context_writers``) that copied the Context before the block was entered
and writes the copy back while the block is open. A write-back resets only the variables the copy
holds, so the shared Context has had a registration before (``_used_context``), as in any process
where one block was entered earlier.

Every function only *observes* and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import contextvars
import gc
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any

from django.dispatch import Signal

from asyncopation.connection.executor import pinned_snapshot, restore_pinned
from asyncopation.testing import QueryCapture, capture_queries
from tests.support.aio import yield_to_the_loop
from tests.support.executors.context_writers import make_writer, write_back
from tests.support.hooks.events import Recorder, hooks
from tests.support.hooks.scenarios import unobserved_fetch

AFTER = "SELECT 'after the write-back'"
KINDS = ["observe", "intercept", "capture_queries"]

type Body = Callable[[], Awaitable[Any]]


@dataclass
class Seen:
    """The SQL every registration of the block was told about."""

    sqls: dict[str, list[str]] = field(default_factory=dict)

    def block(self, kind: str, name: str = "own") -> AbstractContextManager[Any]:
        """A fresh block of ``kind`` that records under ``name``."""
        sqls = self.sqls.setdefault(name, [])
        match kind:
            case "observe":
                return hooks().observe(_Started(sqls))
            case "intercept":
                return hooks().intercept(_interceptor(sqls))
            case "capture_queries":
                return _Capture(sqls)
        raise ValueError(kind)


class _Started(Recorder):
    def __init__(self, sqls: list[str]) -> None:
        super().__init__()
        self._sqls = sqls

    def __call__(self, event: Any) -> None:
        super().__call__(event)
        if event.name == "query_started":
            self._sqls.append(event.sql)


def _interceptor(sqls: list[str]) -> Any:
    async def intercepting(
        execute: Any, sql: str, params: Any, many: bool, context: dict[str, Any]
    ) -> Any:
        sqls.append(sql)
        return await execute(sql, params, many, context)

    return intercepting


class _Capture:
    """``capture_queries()`` whose entries are copied into ``sqls`` when it exits."""

    def __init__(self, sqls: list[str]) -> None:
        self._sqls = sqls
        self._capture: QueryCapture = capture_queries()

    def __enter__(self) -> None:
        self._capture.__enter__()

    def __exit__(self, *exc_info: Any) -> None:
        self._capture.__exit__(*exc_info)
        self._sqls.extend(query.sql for query in self._capture)


def _used_context() -> contextvars.Context:
    """A copy of the current Context in which a block was entered and left."""
    context = contextvars.copy_context()

    def use() -> None:
        with hooks().observe(Recorder()):
            pass

    context.run(use)
    return context


async def across_a_write_back(writer_kind: str, enter: Callable[[], Any], body: Body) -> Any:
    """In one shared Context: a sibling's writer copies it, then ``enter()`` opens this task's blocks,
    then the writer writes its copy back, then ``body()`` runs; the blocks exit last-in first-out."""
    writer = make_writer(writer_kind)
    returned = asyncio.Event()

    async def owner() -> Any:
        await writer.started.wait()
        blocks = enter()
        try:
            writer.release()
            await returned.wait()
            return await body()
        finally:
            writer.release()
            for block in reversed(blocks):
                block.__exit__(None, None, None)

    shared = _used_context()
    async with asyncio.TaskGroup() as group:
        group.create_task(write_back(writer, returned), context=shared)
        owned = group.create_task(owner(), context=shared)
    return owned.result()


def _entered(*blocks: Any) -> list[Any]:
    for block in blocks:
        block.__enter__()
    return list(blocks)


async def statement_after_a_write_back(writer_kind: str, kind: str) -> list[str]:
    """What a block of ``kind`` saw of the statement that ran after the write-back."""
    seen = Seen()
    await across_a_write_back(
        writer_kind, lambda: _entered(seen.block(kind)), lambda: unobserved_fetch(AFTER)
    )
    return seen.sqls["own"]


async def child_after_a_write_back(writer_kind: str) -> list[str]:
    """What the block saw of a child task started after its owner ran a statement."""
    seen = Seen()

    async def body() -> None:
        await unobserved_fetch(AFTER)
        await asyncio.gather(unobserved_fetch("SELECT 'child'"))

    await across_a_write_back(writer_kind, lambda: _entered(seen.block("observe")), body)
    return seen.sqls["own"]


async def interceptor_order_after_a_write_back(writer_kind: str) -> list[str]:
    """The order three interceptors ran in: one inherited from the parent, two of the block."""
    order: list[str] = []

    def named(name: str) -> Any:
        async def intercepting(execute: Any, *args: Any) -> Any:
            order.append(name)
            return await execute(*args)

        return hooks().intercept(intercepting)

    with named("inherited"):
        await across_a_write_back(
            writer_kind,
            lambda: _entered(named("outer"), named("inner")),
            lambda: unobserved_fetch(AFTER),
        )
    return order


async def interceptor_order_with_a_block_entered_after_the_write_back(
    writer_kind: str,
) -> list[str]:
    """The order of an interceptor whose registration a write-back dropped and of one entered after that,
    before any call put the first one back."""
    order: list[str] = []

    def named(name: str) -> Any:
        async def intercepting(execute: Any, *args: Any) -> Any:
            order.append(name)
            return await execute(*args)

        return hooks().intercept(intercepting)

    async def body() -> None:
        with named("inner"):
            await unobserved_fetch(AFTER)

    await across_a_write_back(writer_kind, lambda: _entered(named("outer")), body)
    return order


async def exited_before_a_write_back(writer_kind: str) -> tuple[list[str], int]:
    """The writer's copy holds a registration whose block exits before the copy is written back:
    what it saw afterwards, and how many registrations are kept."""
    seen = Seen()
    block = seen.block("observe")
    writer = make_writer(writer_kind)
    returned = asyncio.Event()

    async def owner() -> None:
        with block:
            started.set()
            await writer.started.wait()
        writer.release()
        await returned.wait()
        await unobserved_fetch(AFTER)

    async def sibling() -> None:
        await started.wait()
        await write_back(writer, returned)

    started = asyncio.Event()
    shared = contextvars.copy_context()
    async with asyncio.TaskGroup() as group:
        group.create_task(owner(), context=shared)
        group.create_task(sibling(), context=shared)
    return seen.sqls["own"], len(hooks()._live)


async def receivers_of_one_send(kind: str) -> list[str]:
    """Two async receivers of one real ``Signal.asend``: one opens a block of ``kind``, the other
    sends a nested signal that started before the block and ends inside it."""
    seen = Seen()
    entered, copied, written = asyncio.Event(), asyncio.Event(), asyncio.Event()
    outer, inner = Signal(), Signal()

    async def nested(**kwargs: Any) -> None:
        copied.set()
        await entered.wait()

    async def sender(**kwargs: Any) -> None:
        await inner.asend(sender=None)
        written.set()

    async def observing(**kwargs: Any) -> None:
        await copied.wait()
        with seen.block(kind):
            entered.set()
            await written.wait()
            await unobserved_fetch(AFTER)

    inner.connect(nested, weak=False)
    outer.connect(sender, weak=False)
    outer.connect(observing, weak=False)
    await asyncio.create_task(outer.asend(sender=None), context=_used_context())
    return seen.sqls["own"]


async def registrations_kept(how: str) -> int:
    """How many Contexts have a kept registration once a block ended ``how``: ``"exit"``,
    ``"exit in another task"``, or ``"abandoned"`` (never exited; the block is collected)."""
    block = hooks().observe(Recorder())

    async def enter() -> None:
        block.__enter__()

    async def leave() -> None:
        block.__exit__(None, None, None)

    match how:
        case "exit":
            with block:
                pass
        case "exit in another task":
            await asyncio.create_task(enter())
            await asyncio.create_task(leave())
        case "abandoned":
            await asyncio.create_task(enter())
            del block
        case _:
            raise ValueError(how)
    await yield_to_the_loop()  # a finished task's Context is freed after its callbacks ran
    gc.collect()
    return len(hooks()._live)


async def receiver_after_a_write_back(writer_kind: str) -> list[str]:
    """What the block saw of a receiver of a send made right after the write-back as ``run_core``
    makes it (``pinned_snapshot()``, then ``asend``, which copies the Context)."""
    seen = Seen()
    signal = Signal()

    async def receiver(**kwargs: Any) -> None:
        await unobserved_fetch("SELECT 'receiver'")

    async def body() -> None:
        signal.connect(receiver, weak=False)
        snapshot = pinned_snapshot()
        await signal.asend(sender=None)
        restore_pinned(snapshot)

    await across_a_write_back(writer_kind, lambda: _entered(seen.block("observe")), body)
    return seen.sqls["own"]


async def in_another_context_of_the_task() -> tuple[int, int, int]:
    """A block entered by a function run with ``Context.run`` inside this task and left open:
    the registrations active in that Context, in the task, and those kept per Context."""
    other = contextvars.copy_context()
    block = hooks().observe(Recorder())
    other.run(block.__enter__)
    counts = len(other.run(hooks().active)), len(hooks().active()), len(hooks()._live)
    other.run(block.__exit__, None, None, None)
    return counts


async def empty_context_inside_a_block() -> int:
    """The registrations active in an empty Context entered inside a block of this task."""
    with hooks().observe(Recorder()):
        return len(contextvars.Context().run(hooks().active))


async def empty_context_after_a_write_back(writer_kind: str) -> tuple[int, int]:
    """The registrations active in an empty Context entered after a write-back dropped this task's
    registration, and then in the task."""

    async def body() -> tuple[int, int]:
        return len(contextvars.Context().run(hooks().active)), len(hooks().active())

    return await across_a_write_back(
        writer_kind, lambda: _entered(hooks().observe(Recorder())), body
    )


async def registration_under_a_reused_id() -> int:
    """The registrations active in this task when the row of another task's open block is stored
    under the id of this task's Context (the id a freed Context had)."""
    block = hooks().observe(Recorder())

    async def enter() -> None:
        block.__enter__()

    await asyncio.create_task(enter())
    (row,) = hooks()._live.values()
    task = asyncio.current_task()
    assert task is not None
    key = id(task.get_context())
    hooks()._live[key] = row
    try:
        return len(hooks().active())
    finally:
        del hooks()._live[key]
        block.__exit__(None, None, None)


def observed_without_a_loop() -> tuple[int, int]:
    """``observe()`` entered outside any task: the registrations active inside, and after it."""
    with hooks().observe(Recorder()):
        inside = len(hooks().active())
    return inside, len(hooks().active())

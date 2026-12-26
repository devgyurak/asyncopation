"""Code outside ``pin()`` that copies the current ``contextvars.Context`` and writes the copy back
when it returns (review R1 of #22), and the block that a sibling task opens meanwhile.

Two such writers, both started by one task of a Context shared with a sibling task (Django's
``_run_parallel`` runs every async receiver of one ``Signal.asend`` in one Context):

- ``nested_asend``: a nested ``Signal.asend`` with one async receiver (``_run_parallel`` copies the
  Context and ``_restore_context`` writes the copy back);
- ``sync_to_async``: ``asgiref.sync.sync_to_async`` of a plain sync function (what every Django
  native async ORM call does: ``acreate``, ``aget``, ``asave``); it never touches asyncopation.

Each writer is in flight between ``started`` (its copy is taken) and ``release()``; ``run()``
returns once the copy was written back. The order is set by events only (the sync function waits
on a ``threading.Event`` that the loop sets; its timeout only bounds a broken run).
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Protocol

import pytest
from asgiref.sync import sync_to_async
from django.dispatch import Signal

from asyncopation._django.release import AFTER_6_1
from asyncopation.connection.executor import current_executor
from tests.support.executors.fakes import GatedDriver

# After Django 6.1 `asend()` awaits its async receivers one by one in the task of the caller: it copies no Context.
WRITERS = ["sync_to_async"] if AFTER_6_1 else ["nested_asend", "sync_to_async"]
PARALLEL_RECEIVERS = pytest.mark.skipif(
    AFTER_6_1, reason="Django awaits the async receivers of a signal one after the other after 6.1"
)
"""For the tests in which two receivers of one send are under way at the same time."""
RECEIVER_TASKS = pytest.mark.skipif(
    AFTER_6_1, reason="After 6.1 a receiver runs in the task of the caller and may use its pin"
)
"""For the tests of what a receiver in a task of its own sees."""
UPDATE = "UPDATE t SET x = 1"
THREAD_WAIT = 30.0
"""Upper bound of the sync function's wait (a failing scenario must not keep the thread)."""

type Opener = Callable[[str], AbstractAsyncContextManager[Any]]


class ContextWriter(Protocol):
    started: asyncio.Event
    """Set once the writer took its copy of the Context (it is in flight)."""

    def release(self) -> None:
        """Let the writer return (and write its copy back)."""

    async def run(self) -> None:
        """Copy the Context, wait for ``release()``, write the copy back."""


class NestedAsend:
    """``await inner.asend(sender=None)`` whose only receiver is async (``_run_parallel``)."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self._may_end = asyncio.Event()
        self._signal = Signal()
        self._signal.connect(self._receiver, weak=False)

    async def _receiver(self, **kwargs: Any) -> None:
        self.started.set()
        await self._may_end.wait()

    def release(self) -> None:
        self._may_end.set()

    async def run(self) -> None:
        await self._signal.asend(sender=None)


class SyncToAsyncHop:
    """``await sync_to_async(plain_function)()`` (thread-sensitive, as Django's async ORM)."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self._may_end = threading.Event()
        self._loop = asyncio.get_running_loop()

    def _blocking(self) -> None:
        self._loop.call_soon_threadsafe(self.started.set)
        self._may_end.wait(THREAD_WAIT)

    def release(self) -> None:
        self._may_end.set()

    async def run(self) -> None:
        await sync_to_async(self._blocking)()


def make_writer(kind: str) -> ContextWriter:
    """A fresh writer of ``kind`` (one of ``WRITERS``); call it inside the running loop."""
    match kind:
        case "nested_asend":
            return NestedAsend()
        case "sync_to_async":
            return SyncToAsyncHop()
    raise ValueError(kind)


async def write_back(writer: ContextWriter, returned: asyncio.Event) -> None:
    """Run ``writer``; ``returned`` is set once its copy was written back (or it failed)."""
    try:
        await writer.run()
    finally:
        returned.set()


@dataclass(frozen=True)
class OwnerAfterHop:
    """What the owner of a block saw of its own alias once a sibling's writer (started before the
    block was opened, so its copy has no entry for the block) had written its copy back."""

    pinned_at_entry: bool
    """``current_executor(alias).pinned`` right after the block was entered."""
    still_mine: bool
    """``current_executor(alias)`` is still the executor of the entry after the write-back."""
    pinned_now: bool
    """``current_executor(alias).pinned`` after the write-back."""
    statement_borrowed: bool
    """The block's next statement took a new connection from the pool (it ran outside the block's
    connection, and so outside its BEGIN / COMMIT) instead of the pinned one."""
    writer_error: BaseException | None
    block_error: BaseException | None


async def open_block_during_write(
    driver: GatedDriver,
    open_block: Opener,
    alias: str,
    writer: ContextWriter,
    returned: asyncio.Event,
    out: dict[str, Any],
) -> None:
    """Once ``writer`` is in flight, open a block on ``alias``, let the writer return, wait for its
    write-back, then look at the alias's executor and run one statement on it (into ``out``)."""
    try:
        await writer.started.wait()
        async with open_block(alias):
            mine = current_executor(alias)
            out["pinned_at_entry"] = mine.pinned
            writer.release()
            await returned.wait()
            now = current_executor(alias)
            out["still_mine"] = now is mine
            out["pinned_now"] = now.pinned
            borrows = driver.borrows
            await now.execute(UPDATE, None)
            out["statement_borrowed"] = driver.borrows > borrows
    finally:
        writer.release()  # a failed block must not leave the writer (or its thread) waiting


def owner_after_hop(
    out: dict[str, Any], writer_error: BaseException | None, block_error: BaseException | None
) -> OwnerAfterHop:
    return OwnerAfterHop(
        out.get("pinned_at_entry", False),
        out.get("still_mine", False),
        out.get("pinned_now", False),
        out.get("statement_borrowed", True),
        writer_error,
        block_error,
    )

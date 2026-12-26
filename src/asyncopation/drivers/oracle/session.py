"""One physical connection, and what a cancel does to it (ADR-0024 Decision 7).

python-oracledb answers a cancel by sending a break and waiting for the server without a limit, which is as long as a row lock
is held. So every call that waits for the server runs in a task of its own: the caller can leave it behind, and close the
connection, which ends it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from contextlib import suppress
from typing import Any

import oracledb

_GRACE = 0.5  # seconds for the server to answer a break, and for the rollback after it


class Calls:
    """The tasks of the calls under way, also of those whose caller has left. ``close()`` of the driver waits for them."""

    __slots__ = ("_tasks",)

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[Any]] = set()

    def start(self, call: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(call)
        self._tasks.add(task)
        task.add_done_callback(self._ended)
        return task

    def _ended(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            task.exception()  # read, so that asyncio does not report the error of a call that was left behind

    async def wait(self, seconds: float) -> None:
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=seconds)


class Session:
    """A connection of the pool. ``in_transaction`` is set between ``begin()`` and the end of the transaction."""

    __slots__ = ("_calls", "connected", "idle_since", "in_transaction", "raw")

    def __init__(self, raw: oracledb.AsyncConnection, calls: Calls) -> None:
        self.raw: Any = raw
        self.connected = True
        self.in_transaction = False
        self.idle_since = 0.0
        self._calls = calls

    def terminate(self) -> None:
        """Close the socket, at once. A call under way ends with an error, and the server rolls back when it notices."""
        if self.connected:
            self.connected = False
            with suppress(Exception):
                self.raw.terminate()

    async def run(self, call: Coroutine[Any, Any, Any]) -> Any:
        """The result of ``call``, a call of python-oracledb. When the caller is cancelled, the call ends within
        ``_GRACE``, or the connection is closed."""
        inner = self._calls.start(call)
        try:
            try:
                await asyncio.wait({inner})
            except asyncio.CancelledError:
                if not await self._is_usable_after(inner):
                    self.terminate()
                raise
            return inner.result()
        finally:
            del inner  # it has the error, whose traceback has this frame (see `raise_as`)

    async def _is_usable_after(self, inner: asyncio.Task[Any]) -> bool:
        """End ``inner``, whose caller was cancelled: whether the connection can be used again."""
        deadline = asyncio.get_running_loop().time() + _GRACE
        try:
            if inner.done():
                answered = (
                    not inner.cancelled()
                )  # it had ended before; the rollback below finds a lost connection
            else:
                inner.cancel()  # sends the break
                await asyncio.wait({inner}, timeout=_GRACE)
                # One that ended with a result or an error of its own crossed the break: what is on the wire is unknown.
                answered = inner.done() and inner.cancelled() and inner.cancelling() == 1
            if not answered or self.in_transaction:
                return False
            return await self._rolled_back(deadline)
        except asyncio.CancelledError:  # cancelled again: the caller gets the first one
            return False
        finally:
            del inner

    async def _rolled_back(self, deadline: float) -> bool:
        back = self._calls.start(self.raw.rollback())
        try:
            await asyncio.wait(
                {back}, timeout=max(0.0, deadline - asyncio.get_running_loop().time())
            )
            return back.done() and not back.cancelled() and back.exception() is None
        finally:
            del back

    async def reset(self) -> None:
        """End what the borrower left open, or close the connection. The caller's cancel is raised, and closes it too."""
        if not self.connected:
            return
        try:
            if self.in_transaction or self.raw.transaction_in_progress:
                self.in_transaction = False
                if not await self._rolled_back(asyncio.get_running_loop().time() + _GRACE):
                    self.terminate()
                    return
            self.raw.autocommit = True
        except Exception:  # lost: the outcome of the borrower's body wins
            self.terminate()
        except BaseException:
            self.terminate()
            raise

    async def close(self) -> None:
        """Log off, within ``_GRACE``."""
        if not self.connected:
            return
        try:
            bye = self._calls.start(self.raw.close())
            await asyncio.wait({bye}, timeout=_GRACE)
        finally:
            self.terminate()

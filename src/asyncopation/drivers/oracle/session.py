"""One physical connection, and what a cancel does to it (ADR-0024 Decision 7).

python-oracledb answers a cancel by sending a break and waiting for the server without a limit, which is as long as a row lock
is held. So every call that waits for the server runs in a task of its own: the caller can leave it behind, and close the
connection, which ends it.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Coroutine
from contextlib import suppress
from typing import Any

import oracledb
from django.db import OperationalError

_GRACE = 0.5  # seconds for the server to answer a break, and for what follows it
_numbers = itertools.count(1)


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
        """Until every call has ended; after ``seconds`` they are cancelled. Their connections are closed by then, but the
        transport of one whose peer reads nothing more never tells them."""
        if self._tasks:
            _ended, left = await asyncio.wait(self._tasks, timeout=seconds)
            for task in left:
                task.cancel()
            if left:
                await asyncio.wait(left, timeout=_GRACE)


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
                    self._leave(inner)
                raise
            except BaseException:  # the coroutine of the caller is closed
                self._leave(inner)
                raise
            if inner.cancelled():  # by `Calls.wait()`, when the driver was closed
                raise OperationalError("the connection was closed while a call was under way")
            return inner.result()
        finally:
            del inner  # it has the error, whose traceback has this frame (see `raise_as`)

    def _leave(self, inner: asyncio.Task[Any]) -> None:
        """Close the connection under ``inner``, whose caller is gone, and end it."""
        self.terminate()
        inner.cancel()  # with data left to send, the closed transport would not tell it

    async def _is_usable_after(self, inner: asyncio.Task[Any]) -> bool:
        """End ``inner``, whose caller was cancelled: whether the connection can be used again."""
        deadline = asyncio.get_running_loop().time() + _GRACE
        try:
            if not inner.done():
                inner.cancel()  # sends the break
                await asyncio.wait({inner}, timeout=_GRACE)
                # One that ended with a result or an error of its own crossed the break.
                if not (inner.done() and inner.cancelled() and inner.cancelling() == 1):
                    return False
            if self.in_transaction:
                return False
            return await self._ends_well(_rolled_back_and_in_step(self.raw), deadline)
        except asyncio.CancelledError:  # cancelled again: the caller gets the first one
            return False
        finally:
            del inner

    async def _ends_well(self, call: Coroutine[Any, Any, bool], deadline: float) -> bool:
        """Whether ``call`` is true by ``deadline``. A call that is late is left to its closed connection."""
        task = self._calls.start(call)
        try:
            left = max(0.0, deadline - asyncio.get_running_loop().time())
            await asyncio.wait({task}, timeout=left)
            return (
                task.done() and not task.cancelled() and task.exception() is None and task.result()
            )
        finally:
            del task

    async def reset(self) -> None:
        """End what the borrower left open, or close the connection. The caller's cancel is raised, and closes it too."""
        if not self.connected:
            return
        try:
            if self.in_transaction or self.raw.transaction_in_progress:
                self.in_transaction = False
                deadline = asyncio.get_running_loop().time() + _GRACE
                if not await self._ends_well(_rolled_back(self.raw), deadline):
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


async def _rolled_back(raw: Any) -> bool:
    await raw.rollback()
    return True


async def _rolled_back_and_in_step(raw: Any) -> bool:
    """Roll back, and ask for a number that no other statement asked for.

    That python-oracledb ended a cancelled call does not mean that its answer was read: some of its waits send no break, as the
    one for the values of ``RETURNING ... INTO``. The next call would then take that answer for its own, and each one after it
    the answer of the one before: a rollback, or a ping, sees nothing wrong."""
    await raw.rollback()
    number = next(_numbers)
    with raw.cursor() as cursor:
        await cursor.execute("SELECT :1 FROM DUAL", [number])
        return await cursor.fetchone() == (number,)

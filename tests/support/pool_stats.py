"""Steps for ``asyncopation.connection.pool_stats()``, with the fake engine and on the live databases."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import subprocess
import sys
from collections.abc import AsyncGenerator, Generator
from dataclasses import dataclass
from typing import Any

from harness.settings import VENDOR
from tests.support.aio import wait_until
from tests.support.lifecycle.loops import run_in_thread_loop


async def read_in_a_task() -> Any:
    from asyncopation.connection import pool_stats

    async def read() -> Any:
        return pool_stats()

    return await asyncio.create_task(read())


async def stats_of_two_loops(alias: str) -> tuple[Any, Any]:
    """The counters here, and in another event loop that opened a pool of its own."""
    from asyncopation.connection import close, pool_stats, setup

    async def open_and_read() -> Any:
        await setup([alias])
        try:
            return pool_stats(alias)
        finally:
            await close()

    return pool_stats(alias), await run_in_thread_loop(open_and_read())


async def stats_while_closing(env: Any) -> Any:
    """What it gives while ``close()`` waits for the driver of the fake engine."""
    from asyncopation.connection import close, pool_stats

    env.script.close_gate = asyncio.Event()

    async def closing_the_driver() -> bool:
        return env.recorder.closes > 0

    task = asyncio.create_task(close())
    try:
        await wait_until(closing_the_driver, interval=0)
        return pool_stats()
    finally:
        env.script.close_gate.set()
        await task


def modules_after_importing_it() -> set[str]:
    code = (
        "import sys; from asyncopation.connection import PoolStats, pool_stats; print(*sys.modules)"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    return set(done.stdout.split())


# -- live ---------------------------------------------------------------------------------------------
class GatedPassword:
    """The password function of the alias (ADR-0027): every new connection asks it, so it can hold one up."""

    def __init__(self, password: str) -> None:
        self._password = password
        self.holding = False
        self.asked = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self, alias: str) -> str:
        if self.holding:
            self.asked.set()
            await self.release.wait()
        return self._password


@contextlib.contextmanager
def pool_of(min_size: int, max_size: int, password: GatedPassword | None = None) -> Generator[None]:
    """``default`` configured with a pool of this size."""
    from django.db import connections

    from asyncopation.connection import configure
    from tests.support.lifecycle.live import patched_alias_settings

    settings = connections.settings["default"]
    pool = {"min_size": min_size, "max_size": max_size, "timeout": 10}
    own = dict(settings.get("ASYNCOPATION", {}))
    options = dict(settings.get("OPTIONS", {}))
    if VENDOR == "postgresql":
        options["pool"] = pool
    else:
        own["pool"] = pool
    if password is not None:
        own["password"] = password
    with patched_alias_settings("default", OPTIONS=options, ASYNCOPATION=own):
        configure()
        yield


async def _settled(**expected: int) -> Any:
    """The counters once they are as expected, or as they are after a while."""
    from asyncopation.connection import pool_stats

    async def reached() -> bool:
        stats = pool_stats()
        return all(getattr(stats, name) == value for name, value in expected.items())

    with contextlib.suppress(TimeoutError):
        await wait_until(reached, interval=0.01)
    return pool_stats()


async def _query() -> None:
    from asyncopation.connection.executor import BorrowedExecutor
    from tests.support.bare_select import SELECT_1

    await BorrowedExecutor("default").fetch_all(SELECT_1, None)


@contextlib.asynccontextmanager
async def _one_lent() -> AsyncGenerator[None]:
    from asyncopation.connection.executor import pin

    async with pin("default"):
        yield


@dataclass(frozen=True)
class Seen:
    before: Any
    during: Any
    after: Any


async def one_of_two_lent() -> Seen:
    from asyncopation.connection import pool_stats, setup

    with pool_of(2, 2):
        await setup()
        before = await _settled(in_use=0, idle=2)
        async with _one_lent():
            during = pool_stats()
        return Seen(before, during, await _settled(in_use=0, idle=2))


async def a_task_waits_for_the_only_connection() -> Seen:
    from asyncopation.connection import setup

    with pool_of(1, 1):
        await setup()
        before = await _settled(in_use=0, idle=1)
        async with _one_lent():
            task = asyncio.create_task(_query())
            during = await _settled(waiting=1)
        await task
        return Seen(before, during, await _settled(in_use=0, idle=1, waiting=0))


async def the_first_connection_is_being_opened() -> Seen:
    """A pool without connections; the query that opens the first one is held up at its password."""
    from django.db import connections

    from asyncopation.connection import pool_stats, setup

    password = GatedPassword(connections.settings["default"]["PASSWORD"])
    with pool_of(0, 2, password):
        await setup()
        before = await _settled(in_use=0)
        password.holding = True
        task = asyncio.create_task(_query())
        try:
            await asyncio.wait_for(password.asked.wait(), 10)
            during = pool_stats()
        finally:
            password.release.set()
            await task
        return Seen(before, during, await _settled(in_use=0, waiting=0))


async def in_rolled_back() -> tuple[Seen, bool]:
    """The test holds one connection. A second task of the test waits for its turn on it, not for a connection of
    the pool; and whether it did wait."""
    from asyncopation import async_atomic
    from asyncopation.connection import pool_stats, setup
    from asyncopation.testing import rolled_back

    started = asyncio.Event()

    async def second() -> None:
        started.set()
        await _query()

    with pool_of(2, 2):
        await setup()
        before = await _settled(in_use=0, idle=2)
        async with rolled_back():
            async with async_atomic():
                task = asyncio.create_task(second(), context=contextvars.Context())
                await asyncio.wait_for(started.wait(), 5)
                await asyncio.sleep(0.05)  # an idle connection of the pool would answer meanwhile
                waited = not task.done()
                during = pool_stats()
            await task
        return Seen(before, during, await _settled(in_use=0, idle=2)), waited

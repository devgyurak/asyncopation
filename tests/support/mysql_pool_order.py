"""Who gets the next connection of ``MySQLDriver`` (#115). ``open_driver()`` is a driver on asyncmy's own pool
with scripted connections, so no server is needed; the scenarios take any driver with as many connections as they
say."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any
from unittest import mock

import asyncmy.pool

from asyncopation.drivers.mysql import driver as driver_module
from tests.support.aio import stop_all
from tests.support.mysql_driver_drift import offline_my_driver
from tests.support.mysql_kill import FakeSession
from tests.support.mysql_server import MYSQL_8_4, server_data

ROUNDS = 20
_LIMIT = 5.0  # seconds after which a scenario counts as stuck

type Start = Callable[..., asyncio.Task[None]]


async def open_driver(
    *,
    size: int = 1,
    idle: int | None = None,
    wait: float = 30.0,
    health_checks: bool = False,
    min_size: int = 1,
) -> Any:
    """An open driver that may have ``size`` connections, ``idle`` of them (default: all) open; only the
    connecting is faked."""
    driver = offline_my_driver(
        None,
        CONN_HEALTH_CHECKS=health_checks,
        ASYNCOPATION={"pool": {"min_size": min_size, "max_size": size, "timeout": wait}},
    )
    await _open(driver, size, size if idle is None else idle)
    return driver


async def _open(driver: Any, size: int = 1, idle: int = 1) -> None:
    pool: Any = asyncmy.pool.Pool(0, size, pool_recycle=-1)
    made = 0

    def connection(**kwargs: Any) -> FakeSession:
        nonlocal made
        session = FakeSession(made)
        made += 1
        return session

    with (
        mock.patch("asyncmy.create_pool", mock.AsyncMock(return_value=pool)),
        mock.patch("asyncmy.connection.Connection", connection),
        mock.patch.object(driver, "_probe", mock.AsyncMock(return_value=server_data(MYSQL_8_4))),
    ):
        await driver.open()
    while len(pool._free) < idle:
        pool._free.append(FakeSession(len(pool._free)))


@asynccontextmanager
async def _borrowers(driver: Any, served: list[Any]) -> AsyncGenerator[Start]:
    """``start(name)`` is a task that borrows a connection and notes its name. None outlives the scenario."""
    tasks: list[asyncio.Task[None]] = []

    async def borrow(name: Any) -> None:
        async with driver.connection():
            served.append(name)

    def start(name: Any) -> asyncio.Task[None]:
        tasks.append(asyncio.create_task(borrow(name)))
        return tasks[-1]

    try:
        async with asyncio.timeout(_LIMIT):
            yield start
    finally:
        await stop_all(tasks)


async def _queue(driver: Any, start: Start, count: int) -> list[asyncio.Task[None]]:
    """``count`` borrows that wait, in this order."""
    tasks = [start(i) for i in range(count)]
    await _loop_steps()
    assert driver.pool_stats().waiting == count
    return tasks


async def _loop_steps() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def borrows_that_overtook_a_waiting_one(driver: Any) -> int:
    """One task gives the only connection back and asks for it again at once, ``ROUNDS`` times, while another
    task waits for it."""
    served: list[Any] = []
    async with _borrowers(driver, served) as start:
        async with driver.connection():
            waiter = (await _queue(driver, start, 1))[0]
        for _ in range(ROUNDS):
            async with driver.connection():
                served.append("later")
                await asyncio.sleep(0)
        await waiter
    return served.index(0)


async def order_served(driver: Any, *, connections: int = 1) -> list[Any]:
    """All ``connections`` are borrowed, five borrows wait, and the connections come back one by one."""
    served: list[Any] = []
    async with _borrowers(driver, served) as start:
        held = [driver.connection() for _ in range(connections)]
        async with AsyncExitStack() as stack:
            for borrow in held:
                await stack.enter_async_context(borrow)
            tasks = await _queue(driver, start, 5)
        await asyncio.gather(*tasks)
    return served


async def order_served_without_a_cancelled_one(driver: Any, *, as_its_turn_comes: bool) -> Any:
    """The first of three waiting borrows is cancelled: while it waits, or in the tick the connection comes back.
    Who was served, and the pool afterwards."""
    served: list[Any] = []
    async with _borrowers(driver, served) as start:
        async with driver.connection():
            tasks = await _queue(driver, start, 3)
            if not as_its_turn_comes:
                tasks[0].cancel()
                await _loop_steps()
        tasks[0].cancel()
        await asyncio.wait(tasks)
    return served, driver.pool_stats()


async def order_served_after_a_timeout(driver: Any) -> tuple[BaseException | None, list[Any]]:
    """The first waiting borrow runs into the pool's ``timeout``, a later one does not."""
    served: list[Any] = []
    async with _borrowers(driver, served) as start:
        async with driver.connection():
            first = (await _queue(driver, start, 1))[0]
            await asyncio.wait([first])
            second = start("second")
            await _loop_steps()
        await second
    return first.exception(), served


@dataclass(frozen=True)
class AfterAFailure:
    first: type[Any]
    served: list[Any]
    overtook: int


async def borrow_after_one_that_failed(step: str) -> AfterAFailure:
    """The only connection's borrow fails in one ``step``: opening a connection (``connect``), a health check that
    is cancelled (``ping``), the reset when it goes back (``reset``), or the pool taking it back (``give-back``).
    The borrow after it, and whether the driver still serves in order."""
    driver = await open_driver(
        idle=0 if step == "connect" else 1,
        health_checks=step == "ping",
        min_size=0 if step == "connect" else 1,
    )
    pool = driver._pool
    broken = OSError(step)
    served: list[Any] = []
    async with _borrowers(driver, served) as start:
        with _broken(step, pool, broken):
            failed = start("first")
            await asyncio.wait([failed])
        first = asyncio.CancelledError if failed.cancelled() else type(failed.exception())
        served.clear()
        pool._free.clear()
        pool._free.append(FakeSession(2))
        pool._free[0].ping = mock.AsyncMock()
        await start("next")
    return AfterAFailure(first, served, await borrows_that_overtook_a_waiting_one(driver))


def _broken(step: str, pool: Any, error: BaseException) -> Any:
    if step == "connect":
        return mock.patch.object(asyncmy.pool, "connect", mock.AsyncMock(side_effect=error))
    if step == "ping":
        cancelled = mock.AsyncMock(side_effect=asyncio.CancelledError)
        return mock.patch.object(pool._free[0], "ping", cancelled, create=True)
    if step == "reset":
        return mock.patch.object(driver_module.MySQLConnection, "reset", side_effect=error)
    release = pool.release

    def give_back(raw: Any) -> None:
        release(raw)
        raise error

    return mock.patch.object(pool, "release", give_back)


async def borrows_at_the_same_time(driver: Any, count: int) -> int:
    """``count`` borrows that are all on at once, or a timeout."""
    async with asyncio.timeout(_LIMIT), AsyncExitStack() as stack:
        for _ in range(count):
            await stack.enter_async_context(driver.connection())
        return driver.pool_stats().in_use


async def borrows_while_the_pool_grows() -> tuple[set[Any], int]:
    """Three connections at most, one open and borrowed. A borrow opens the second one and a borrow with a turn
    waits for it; the first connection comes back and one more borrow asks. Who was served, and how many can be
    borrowed at once afterwards."""
    driver = await open_driver(size=3, idle=1)
    may_connect = asyncio.Event()

    async def connect(**kwargs: Any) -> FakeSession:
        await may_connect.wait()
        return FakeSession(9)

    served: list[Any] = []
    with mock.patch.object(asyncmy.pool, "connect", connect):
        async with _borrowers(driver, served) as start:
            async with driver.connection():
                opening, behind = await _queue(driver, start, 2)
            late = start("late")
            await _loop_steps()
            may_connect.set()
            await asyncio.gather(opening, behind, late)
        return set(served), await borrows_at_the_same_time(driver, 3)


@dataclass(frozen=True)
class ClosedWhileWaiting:
    errors: list[BaseException | None]
    before_close_returned: bool


async def close_while_borrows_wait(driver: Any) -> ClosedWhileWaiting:
    """``close()`` while the only connection is borrowed and two borrows wait. It comes back after they ended."""
    async with _borrowers(driver, []) as start:
        async with driver.connection():
            tasks = await _queue(driver, start, 2)
            closing = asyncio.create_task(driver.close())
            await asyncio.wait(tasks)
            before = not closing.done()
        await closing
    return ClosedWhileWaiting([task.exception() for task in tasks], before)


async def reopen_while_an_old_borrow_goes_on() -> tuple[list[Any], int]:
    """The driver is closed and opened again while a borrow of the first pool goes on: who the second pool serves
    meanwhile, and how many overtook a waiting borrow once the old one has ended."""
    driver = await open_driver()
    served: list[Any] = []
    async with _borrowers(driver, served) as start, driver.connection():
        with mock.patch.object(driver_module, "_CLOSE_TIMEOUT", 0.05):
            await driver.close()
        await _open(driver)
        await start("reopened")
    return served, await borrows_that_overtook_a_waiting_one(driver)

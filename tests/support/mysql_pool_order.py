"""Who gets the next connection of ``MySQLDriver`` (#115). ``open_driver()`` is a driver on asyncmy's own pool
with scripted connections, so no server is needed; the scenarios take any driver with one connection."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any
from unittest import mock

import asyncmy.pool

from asyncopation.drivers.mysql import driver as driver_module
from tests.support.mysql_driver_drift import offline_my_driver
from tests.support.mysql_kill import FakeSession
from tests.support.mysql_server import MYSQL_8_4, server_data

ROUNDS = 20
_LIMIT = 5.0  # seconds after which a scenario counts as stuck


def _pool_of(*raws: FakeSession) -> Any:
    pool: Any = asyncmy.pool.Pool(0, len(raws), pool_recycle=-1)
    pool._free.extend(raws)
    return pool


async def open_driver(*, size: int = 1, wait: float = 30.0, health_checks: bool = False) -> Any:
    """An open driver with ``size`` connections; only the connecting is faked."""
    driver = offline_my_driver(
        None,
        CONN_HEALTH_CHECKS=health_checks,
        ASYNCOPATION={"pool": {"min_size": 1, "max_size": size, "timeout": wait}},
    )
    await _open(driver, size)
    return driver


async def _open(driver: Any, size: int = 1) -> None:
    pool = _pool_of(*(FakeSession(i) for i in range(size)))
    with (
        mock.patch("asyncmy.create_pool", mock.AsyncMock(return_value=pool)),
        mock.patch.object(driver, "_probe", mock.AsyncMock(return_value=server_data(MYSQL_8_4))),
    ):
        await driver.open()


async def _borrow(driver: Any, name: Any, served: list[Any]) -> None:
    async with driver.connection():
        served.append(name)


async def _queue(driver: Any, count: int, served: list[Any]) -> list[asyncio.Task[None]]:
    """``count`` borrows that wait, in this order."""
    tasks = [asyncio.create_task(_borrow(driver, i, served)) for i in range(count)]
    await _turns_of_the_loop()
    assert driver.pool_stats().waiting == count
    return tasks


async def _turns_of_the_loop() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def borrows_that_overtook_a_waiting_one(driver: Any) -> int:
    """One task gives the only connection back and asks for it again at once, ``ROUNDS`` times, while another
    task waits for it."""
    served: list[Any] = []
    async with asyncio.timeout(_LIMIT):
        async with driver.connection():
            waiter = (await _queue(driver, 1, served))[0]
        for _ in range(ROUNDS):
            async with driver.connection():
                served.append("later")
                await asyncio.sleep(0)
        await waiter
    return served.index(0)


async def order_served(driver: Any, *, waiting: int = 5) -> list[Any]:
    served: list[Any] = []
    async with asyncio.timeout(_LIMIT):
        async with driver.connection():
            tasks = await _queue(driver, waiting, served)
        await asyncio.gather(*tasks)
    return served


async def order_served_without_a_cancelled_one(driver: Any, *, as_its_turn_comes: bool) -> Any:
    """The first of three waiting borrows is cancelled: while it waits, or in the tick the connection comes back.
    Who was served, and the pool afterwards."""
    served: list[Any] = []
    async with asyncio.timeout(_LIMIT):
        async with driver.connection():
            tasks = await _queue(driver, 3, served)
            if not as_its_turn_comes:
                tasks[0].cancel()
                await _turns_of_the_loop()
        tasks[0].cancel()
        await asyncio.wait(tasks)
    return served, driver.pool_stats()


async def order_served_after_a_timeout(driver: Any) -> tuple[BaseException | None, list[Any]]:
    """The first waiting borrow runs into the pool's ``timeout``, a later one does not."""
    served: list[Any] = []
    async with asyncio.timeout(_LIMIT):
        async with driver.connection():
            first = (await _queue(driver, 1, served))[0]
            await asyncio.wait([first])
            second = asyncio.create_task(_borrow(driver, "second", served))
            await _turns_of_the_loop()
        await second
    return first.exception(), served


async def borrow_after_one_that_failed(step: str) -> list[Any]:
    """The only connection's borrow fails in one step, and the connection is lost: opening a connection (``connect``),
    a health check that is cancelled (``ping``), or the reset when it goes back (``reset``). The borrow after it."""
    driver = await open_driver(health_checks=step == "ping")
    free = driver._pool._free
    free[0].ping = mock.AsyncMock(side_effect=asyncio.CancelledError)
    if step == "connect":
        free.clear()
    with (
        mock.patch.object(asyncmy.pool, "connect", side_effect=OSError("scripted")),
        mock.patch.object(driver_module.MySQLConnection, "reset", side_effect=OSError("scripted")),
    ):
        failed = asyncio.create_task(_borrow(driver, "first", []))
        await asyncio.wait([failed])
    assert failed.cancelled() or failed.exception() is not None
    free.clear()
    free.append(FakeSession(2))
    free[0].ping = mock.AsyncMock()
    served: list[Any] = []
    async with asyncio.timeout(_LIMIT):
        await _borrow(driver, "next", served)
    return served


async def borrows_at_the_same_time(driver: Any) -> int:
    async with asyncio.timeout(_LIMIT), driver.connection(), driver.connection():
        return driver.pool_stats().in_use


@dataclass(frozen=True)
class ClosedWhileWaiting:
    errors: list[BaseException | None]
    waited: float
    served_after_reopening: list[Any]
    overtook_after_reopening: int


async def close_while_borrows_wait() -> ClosedWhileWaiting:
    """``close()`` with one connection borrowed for longer than it waits and two borrows waiting; then the driver
    is opened again while the old borrow still goes on."""
    driver = await open_driver()
    served: list[Any] = []
    async with asyncio.timeout(_LIMIT):
        async with driver.connection():
            tasks = await _queue(driver, 2, served)
            with mock.patch.object(driver_module, "_CLOSE_TIMEOUT", 0.3):
                started = time.monotonic()
                closing = asyncio.create_task(driver.close())
                await asyncio.wait(tasks)
                waited = time.monotonic() - started
                await closing
            await _open(driver)
            await _borrow(driver, "reopened", served)
        overtook = await borrows_that_overtook_a_waiting_one(driver)
    return ClosedWhileWaiting([task.exception() for task in tasks], waited, served, overtook)

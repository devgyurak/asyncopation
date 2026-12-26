"""A stand-in for python-oracledb's ``AsyncConnection``: a call waits until the test lets it go, as a call that waits for
the server does. ``answers_breaks`` is what the server does with the break that a cancel sends."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any
from unittest import mock

import oracledb
from oracledb import errors

from asyncopation.drivers.oracle import OracleDriver
from asyncopation.drivers.oracle import driver as driver_module
from asyncopation.drivers.oracle import session as session_module

SETTINGS: dict[str, Any] = {
    "USER": "scott",
    "PASSWORD": "tiger",
    "HOST": "db",
    "PORT": "1521",
    "NAME": "FREE",
    "OPTIONS": {},
    "TIME_ZONE": None,
}


def oracle_error(number: int, text: str = "boom") -> Any:
    """The error python-oracledb raises for ``number`` of the server."""
    details = errors._Error(f"ORA-{number:05}: {text}", code=number)
    return details.exc_type(details)


class FakeCursor:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection
        self.arraysize = 100
        self.prefetchrows = 2
        self.description: Any = None
        self.rowcount = 0
        self.outputtypehandler: Any = None
        self.closed = False
        self.input_sizes: Any = None
        self._rows: list[Any] = []

    def setinputsizes(self, *args: Any, **kwargs: Any) -> None:
        self.input_sizes = args or kwargs

    async def execute(self, sql: str, params: Any = None) -> None:
        await self.connection.call(sql, params)
        self._rows = list(self.connection.rows)
        self.description = [("N",)] if self._rows else None

    async def executemany(self, sql: str, params: Any) -> None:
        await self.connection.call(sql, params)
        self.rowcount = len(params)

    async def fetchall(self) -> list[Any]:
        return self._rows

    async def fetchmany(self, size: int) -> list[Any]:
        await self.connection.call("fetch", size)
        rows, self._rows = self._rows[:size], self._rows[size:]
        return rows

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


class FakeConnection:
    version = "23.26.0.0.0"

    def __init__(self, world: World) -> None:
        self.world = world
        self.autocommit = False
        self.stmtcachesize = 0
        self.transaction_in_progress = False
        self.healthy = True
        self.terminated = False
        self.rows: list[Any] = []
        self.sent: list[tuple[str, Any]] = []
        self.fails: dict[str, oracledb.Error] = {}
        self.waits: set[str] = set()  # the calls that the server does not answer by itself
        self.answers_breaks = True
        self.arrived: dict[str, asyncio.Event] = defaultdict(asyncio.Event)
        self._gone = asyncio.Event()

    async def call(self, name: str, params: Any = None) -> None:
        self.sent.append((name, params))
        self.arrived[name].set()
        await asyncio.sleep(0)
        if name in self.waits:
            try:
                await self._gone.wait()
            except asyncio.CancelledError:
                if not self.answers_breaks:  # the driver waits for the answer without a limit
                    with suppress(asyncio.CancelledError):
                        await self._gone.wait()
                raise
            raise oracle_error(3113, "end-of-file on communication channel")
        if name in self.fails:
            raise self.fails[name]

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    async def commit(self) -> None:
        await self.call("COMMIT")
        self.transaction_in_progress = False

    async def rollback(self) -> None:
        await self.call("ROLLBACK")
        self.transaction_in_progress = False

    async def ping(self) -> None:
        await self.call("PING")

    async def close(self) -> None:
        await self.call("LOGOFF")

    def is_healthy(self) -> bool:
        return self.healthy

    def terminate(self) -> None:
        self.terminated = True
        self._gone.set()

    @property
    def setup(self) -> list[str]:
        """What was sent to set the session up."""
        return [name for name, _params in self.sent if name.startswith("ALTER SESSION")]

    @property
    def statements(self) -> list[str]:
        """What was sent after the setup of the session."""
        return [
            name
            for name, _params in self.sent
            if not name.startswith(("ALTER SESSION", "SELECT 1 FROM DUAL"))
        ]


class World:
    """The server: every connection that was opened, in order."""

    def __init__(self) -> None:
        self.connections: list[FakeConnection] = []
        self.prepare: Callable[[FakeConnection], None] = lambda connection: None

    async def connect(self, **kwargs: Any) -> FakeConnection:
        await asyncio.sleep(0)
        connection = FakeConnection(self)
        self.prepare(connection)
        self.connections.append(connection)
        return connection


class opened:
    """``async with opened(pool options) as (driver, world)``."""

    def __init__(self, health_checks: bool = False, grace: float = 0.02, **pool: Any) -> None:
        self.world = World()
        settings = {**SETTINGS, "CONN_HEALTH_CHECKS": health_checks, "ASYNCOPATION": {"pool": pool}}
        self.driver = OracleDriver.from_settings("default", settings, use_tz=True)
        self._patches = (
            mock.patch.object(driver_module.oracledb, "connect_async", self.world.connect),
            mock.patch.object(session_module, "_GRACE", grace),
        )

    async def __aenter__(self) -> tuple[OracleDriver, World]:
        for patch in self._patches:
            patch.start()
        try:
            await self.driver.open()
        except BaseException:
            self._stop()
            raise
        return self.driver, self.world

    async def __aexit__(self, *exc_info: object) -> None:
        try:
            await self.driver.close()
        finally:
            self._stop()

    def _stop(self) -> None:
        for patch in self._patches:
            patch.stop()


async def _reached(connection: FakeConnection, name: str) -> None:
    """Until ``name`` is under way: a call yields twice before it waits."""
    await connection.arrived[name].wait()
    await asyncio.sleep(0)
    await asyncio.sleep(0)


async def cancelled_in(
    driver: OracleDriver,
    raw: FakeConnection,
    call: Callable[[Any], Awaitable[Any]],
    name: str,
    times: int = 1,
) -> type[BaseException] | None:
    """Borrow, run ``call`` until the server has ``name``, and cancel it ``times`` times. The type of what it raises."""

    async def body() -> None:
        async with driver.connection() as connection:
            await call(connection)

    task = asyncio.create_task(body())
    async with asyncio.timeout(5):
        await _reached(raw, name)
        for _ in range(times):
            task.cancel()
            await asyncio.sleep(0)
        outcome = (await asyncio.gather(task, return_exceptions=True))[0]
    return type(outcome) if isinstance(outcome, BaseException) else None


async def waiting_statement(connection: Any) -> None:
    await connection.execute("WAIT", None)


async def waiting_in_a_transaction(connection: Any) -> None:
    await connection.begin()
    await connection.execute("WAIT", None)


async def waiting_commit(connection: Any) -> None:
    await connection.begin()
    await connection.commit()


async def order_of_turns(driver: OracleDriver, borrowers: int) -> list[int]:
    """The order in which tasks that asked one after the other for the only connection got it."""
    order: list[int] = []

    async def borrow(number: int) -> None:
        async with driver.connection():
            order.append(number)
            await asyncio.sleep(0)

    async with asyncio.TaskGroup() as group:
        for number in range(borrowers):
            group.create_task(borrow(number))
    return order


async def cancelled_waiters(driver: OracleDriver, waiters: int) -> None:
    """``waiters`` tasks ask for the only connection while it is lent, and are cancelled."""

    async def borrow() -> None:
        async with driver.connection():
            pass

    async with driver.connection():
        tasks = [asyncio.create_task(borrow()) for _ in range(waiters)]
        await asyncio.sleep(0)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def grow_old(driver: OracleDriver, seconds: float) -> None:
    """The idle connections have been idle for ``seconds`` longer."""
    pool: Any = driver._pool
    for session in pool._idle:
        session.idle_since -= seconds

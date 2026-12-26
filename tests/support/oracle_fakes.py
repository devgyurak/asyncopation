"""A stand-in for python-oracledb's ``AsyncConnection``: a call waits until the test lets it go, as a call that waits for
the server does. ``answers_breaks`` is what the server does with the break that a cancel sends."""

from __future__ import annotations

import asyncio
import gc
import weakref
from collections import defaultdict
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any
from unittest import mock

import oracledb
from django.db import DatabaseError
from oracledb import errors

from asyncopation._django.oracle_params import SESSION_SQL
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
        try:
            await self.connection.call(sql, params)
        except oracledb.Error:
            self.connection.transaction_in_progress = (
                True  # the rows before the error, also with autocommit
            )
            raise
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
    def __init__(self, world: World) -> None:
        self.world = world
        self.version = world.version
        self.cursors: list[FakeCursor] = []
        self.autocommit = False
        self.stmtcachesize = 0
        self.transaction_in_progress = False
        self.healthy = True
        self.terminated = False
        self.rows: list[Any] = []
        self.sent: list[tuple[str, Any]] = []
        self.fails: dict[str, Exception | Callable[[], Exception]] = {}
        self.waits: set[str] = set()  # the calls that the server does not answer by itself
        self.answers_breaks = True
        self.slow_breaks = (
            False  # every call that is under way ignores a break until the connection is closed
        )
        self.crosses_breaks = False  # the answer of a call was on its way when it was cancelled
        self.busy = 0
        self.arrived: dict[str, asyncio.Event] = defaultdict(asyncio.Event)
        self._gone = asyncio.Event()

    async def call(self, name: str, params: Any = None) -> None:
        if self.terminated:
            raise client_error("DPY-1001")
        self.sent.append((name, params))
        self.arrived[name].set()
        self.busy += 1
        try:
            await self._answer(name)
        finally:
            self.busy -= 1
        if name == "Q" and not self.autocommit:
            self.transaction_in_progress = True

    async def _answer(self, name: str) -> None:
        try:
            await asyncio.sleep(0)
            if name in self.waits:
                await self._gone.wait()
                raise oracle_error(3113, "end-of-file on communication channel")
        except asyncio.CancelledError:
            if self.crosses_breaks and name == "Q":
                return
            if self.slow_breaks or (name in self.waits and not self.answers_breaks):
                with suppress(
                    asyncio.CancelledError
                ):  # the driver waits for the answer without a limit
                    await self._gone.wait()
            raise
        if name in self.fails:
            failure = self.fails[name]
            raise failure if isinstance(failure, Exception) else failure()

    def cursor(self) -> FakeCursor:
        self.cursors.append(FakeCursor(self))
        return self.cursors[-1]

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
        self.version = "23.26.0.0.0"
        self.lets_in = asyncio.Event()
        self.lets_in.set()
        self.asked_again = asyncio.Event()  # a borrow asks for a connection while nobody is let in
        self.prepare: Callable[[FakeConnection], None] = lambda connection: None

    async def connect(self, **kwargs: Any) -> FakeConnection:
        await asyncio.sleep(0)
        if not self.lets_in.is_set():
            self.asked_again.set()
        await self.lets_in.wait()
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
) -> tuple[bool, bool]:
    """Borrow, run ``call`` until the server has ``name``, and cancel it ``times`` times. Whether it ended as cancelled,
    and whether its connection was closed when the pool had it back."""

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
    return isinstance(outcome, asyncio.CancelledError), raw.terminated


async def waiting_statement(connection: Any) -> None:
    await connection.execute("WAIT", None)


async def waiting_query(connection: Any) -> None:
    await connection.execute("Q", None)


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


def client_error(full_code: str) -> Any:
    """An error of python-oracledb's own, such as ``DPY-1001``."""
    details = errors._Error(f"{full_code}: boom")
    return details.exc_type(details)


class _Local:
    """Something in the frame of the caller."""


async def _fails(call: str, driver: OracleDriver, seen: list[weakref.ref[Any]]) -> None:
    local = _Local()
    seen.append(weakref.ref(local))
    if call == "acquire":
        pool: Any = driver._pool
        pool._idle.clear()
        async with driver.connection():
            pass
        return
    async with driver.connection() as connection:
        if call == "an error of a converter":
            await connection.fetch_all("ODD", None)
        await connection.begin()
        if call == "stream":
            async with connection.stream("BAD", None, 2) as chunks:
                await anext(chunks)
        elif call == "commit":
            await connection.commit()
        else:
            await getattr(connection, call)("BAD", [{"a": 1}] if call == "execute_many" else None)


async def held_by_an_error(call: str) -> list[str]:
    """What is alive after the error of ``call`` was dropped, without the cyclic garbage collector: the frame that
    called it, the error, its cause."""
    seen: list[weakref.ref[Any]] = []
    context = opened()
    context.world.prepare = lambda raw: raw.fails.update(
        {"BAD": _no_table, "COMMIT": _no_table, "ODD": lambda: OddError("a converter failed")}
    )
    gc.collect()
    gc.disable()
    try:
        async with context as (driver, world):
            if call in ("acquire", "open"):
                world.prepare = lambda raw: raw.fails.update({SESSION_SQL[0]: _no_table})
            if call == "open":
                await driver.close()
                await _drop_the_error(_opens(driver, seen), seen)
            else:
                await _drop_the_error(_fails(call, driver, seen), seen)
            await asyncio.sleep(0)
            assert len(seen) >= 2, call
            names = ("caller", "error", "cause")
            return [name for name, ref in zip(names, seen, strict=False) if ref() is not None]
    finally:
        gc.enable()


class OddError(Exception):
    """An error that is not one of the driver's."""


def _no_table() -> Exception:
    return oracle_error(942)


async def _opens(driver: OracleDriver, seen: list[weakref.ref[Any]]) -> None:
    local = _Local()
    seen.append(weakref.ref(local))
    await driver.open()


async def _drop_the_error(call: Awaitable[None], seen: list[weakref.ref[Any]]) -> None:
    try:
        await call
    except (DatabaseError, OddError) as exc:
        seen.append(weakref.ref(exc))
        if exc.__cause__ is not None:
            seen.append(weakref.ref(exc.__cause__))


CALLS: dict[str, tuple[Callable[[Any], Awaitable[Any]], str]] = {}


def _call(name: str, sent: str) -> Callable[[Any], Any]:
    def register(body: Any) -> Any:
        CALLS[name] = (body, sent)
        return body

    return register


@_call("fetch_all", "Q")
async def _fetch_all(connection: Any) -> None:
    await connection.fetch_all("Q", None)


@_call("execute", "Q")
async def _execute(connection: Any) -> None:
    await connection.execute("Q", None)


@_call("execute_many", "Q")
async def _execute_many(connection: Any) -> None:
    await connection.execute_many("Q", [{"a": 1}, {"a": 2}])


@_call("stream", "fetch")
async def _stream(connection: Any) -> None:
    async with connection.stream("Q", None, 1) as chunks:
        async for _chunk in chunks:
            pass


@_call("transaction", "COMMIT")
async def _transaction(connection: Any) -> None:
    await connection.begin()
    await connection.execute("Q", None)
    await connection.savepoint("s")
    await connection.rollback_to_savepoint("s")
    await connection.commit()


@_call("rollback", "ROLLBACK")
async def _rollback(connection: Any) -> None:
    await connection.begin()
    await connection.execute("Q", None)
    await connection.rollback()


@_call("left open", "ROLLBACK")
async def _left_open(connection: Any) -> None:
    await connection.begin()
    await connection.execute("Q", None)


@dataclass
class Swept:
    """What cancelling a call at each step of the loop left behind."""

    steps: int = 0
    lent_in_a_transaction: list[int] = field(default_factory=list)
    lent_with_a_call: list[int] = field(default_factory=list)
    turns_lost: list[int] = field(default_factory=list)
    reported: list[str] = field(default_factory=list)


async def cancelled_at_every_step(
    call: str, times: int, answers: bool, empty_pool: bool = False
) -> Swept:
    """Borrow, run ``call`` and give the connection back, cancelled ``times`` times after 0, 1, 2, ... steps of the loop
    until it ends by itself; each on a new server. ``answers``: the server answers a break."""
    swept = Swept()
    asyncio.get_running_loop().set_exception_handler(
        lambda _loop, context: swept.reported.append(str(context))
    )
    body = CALLS[call][0]

    async def run(driver: OracleDriver) -> None:
        async with driver.connection() as connection:
            await body(connection)

    ended = False
    while not ended:
        async with opened(max_size=1, timeout=2, grace=0.001) as (driver, world):
            if empty_pool:
                grow_old(driver, 10_000)
            for raw in world.connections:
                raw.rows = [(1,), (2,)]
                raw.slow_breaks = not answers
            task = asyncio.create_task(run(driver))
            for _ in range(swept.steps):
                await asyncio.sleep(0)
            for _ in range(times):
                task.cancel()
                await asyncio.sleep(0)
            outcome = (await asyncio.gather(task, return_exceptions=True))[0]
            ended = not isinstance(outcome, asyncio.CancelledError)
            if ended and outcome is not None:
                raise outcome
            async with driver.connection() as connection:
                raw: Any = connection._session and connection._session.raw
                if raw.transaction_in_progress or not raw.autocommit:
                    swept.lent_in_a_transaction.append(swept.steps)
                if raw.busy:
                    swept.lent_with_a_call.append(swept.steps)
            if driver.pool_stats().in_use or driver.pool_stats().waiting:
                swept.turns_lost.append(swept.steps)
        swept.steps += 1
    gc.collect()  # an error that nobody read is reported when its task goes
    await asyncio.sleep(0)
    return swept


async def closing_beside(driver: OracleDriver, body: Callable[[], Awaitable[Any]]) -> Any:
    """``close()`` the driver, and run ``body`` once that waits for the borrowed connection. What ``body`` raises or gives."""
    closing = asyncio.create_task(driver.close())
    for _ in range(5):
        await asyncio.sleep(0)
    try:
        return await body()
    except Exception as exc:
        return exc
    finally:
        async with asyncio.timeout(5):
            await closing


async def borrow_that_waits_for(driver: OracleDriver, world: World, *, connect: bool) -> Any:
    """A borrow that waits for its turn, or (``connect``) for the server to let it in, while the driver closes. What it
    raises."""

    async def borrow() -> None:
        async with driver.connection():
            pass

    if connect:
        world.lets_in.clear()
        grow_old(driver, 10_000)
        waiting = asyncio.create_task(borrow())
        await world.asked_again.wait()
        await driver.close()
        world.lets_in.set()
        return (await asyncio.gather(waiting, return_exceptions=True))[0]
    async with driver.connection():
        waiting = asyncio.create_task(borrow())
        await asyncio.sleep(0)
        closing = asyncio.create_task(driver.close())
        async with asyncio.timeout(1):
            outcome = (await asyncio.gather(waiting, return_exceptions=True))[0]
    await closing
    return outcome


def calls_under_way(driver: OracleDriver) -> int:
    return len(driver._calls._tasks)


async def wait_for_a_turn(driver: OracleDriver) -> asyncio.Task[Any]:
    """A borrow that waits, because every connection is lent."""
    waiting = asyncio.create_task(driver.connection().__aenter__())
    await asyncio.sleep(0)
    return waiting

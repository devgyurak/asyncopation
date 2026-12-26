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
from types import SimpleNamespace
from typing import Any
from unittest import mock

import oracledb
from django.db import DatabaseError
from django.db.backends.oracle.base import DatabaseWrapper
from oracledb import errors

from asyncopation._django.oracle_params import SESSION_SQL
from asyncopation.drivers.oracle import OracleDriver
from asyncopation.drivers.oracle import driver as driver_module
from asyncopation.drivers.oracle import session as session_module

ASK_A_NUMBER = "SELECT :1 FROM DUAL"  # what the driver asks after a cancel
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

    def var(self, _kind: Any, **_options: Any) -> Any:
        return SimpleNamespace(getvalue=lambda: self.connection.returned)

    def setinputsizes(self, *args: Any, **kwargs: Any) -> None:
        if self.connection.refuses is not None:
            raise self.connection.refuses
        self.input_sizes = args or kwargs

    async def execute(self, sql: str, params: Any = None) -> None:
        asks_a_number = sql == ASK_A_NUMBER
        answer = [tuple(params)] if asks_a_number else list(self.connection.rows)
        self._rows = await self.connection.call(sql, params, answer)
        is_query = asks_a_number or bool(self._rows) or sql.startswith("SELECT")
        self.description = [("N",)] if is_query else None

    async def executemany(self, sql: str, params: Any) -> None:
        try:
            await self.connection.call(sql, params)
        except oracledb.Error:
            self.connection._transaction_in_progress = (
                True  # the rows before the error, also with autocommit
            )
            raise
        self.rowcount = len(params)

    async def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None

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
        self.connection._verify_connected()  # python-oracledb's does, and `close()` does not
        self.close()


class FakeConnection:
    def __init__(self, world: World) -> None:
        self.world = world
        self.version = world.version
        self.cursors: list[FakeCursor] = []
        self.terminated = False
        self._autocommit = False
        self._transaction_in_progress = False
        self.stmtcachesize = 0
        self.healthy = True
        self.rows: list[Any] = []
        self.sent: list[tuple[str, Any]] = []
        self.fails: dict[str, Exception | Callable[[], Exception]] = {}
        self.waits: set[str] = set()  # the calls that the server does not answer by itself
        self.answers_breaks = True
        self.slow_breaks = (
            False  # every call that is under way ignores a break until the connection is closed
        )
        self.returned: list[Any] = []  # the values of a variable of ``RETURNING ... INTO``
        self.refuses: Exception | None = None  # what it says to every value
        self.unread = 0  # a cancelled "Q" ends at once, with so many answers still on their way
        self.owed: list[Any] = []  # the answers that nobody has read
        self.crosses_breaks = False  # the answer of a call was on its way when it was cancelled
        self.busy = 0
        self.arrived: dict[str, asyncio.Event] = defaultdict(asyncio.Event)
        self._gone = asyncio.Event()

    def _verify_connected(self) -> None:
        if self.terminated:
            raise client_error("DPY-1001")

    @property
    def autocommit(self) -> bool:
        self._verify_connected()
        return self._autocommit

    @autocommit.setter
    def autocommit(self, value: bool) -> None:
        self._verify_connected()
        self._autocommit = value

    @property
    def transaction_in_progress(self) -> bool:
        self._verify_connected()
        return self._transaction_in_progress

    async def call(self, name: str, params: Any = None, answer: Any = ()) -> Any:
        """The answer of the server: the oldest one that nobody has read."""
        self._verify_connected()
        self.sent.append((name, params))
        self.arrived[name].set()
        self.busy += 1
        try:
            await self._answer(name)
        finally:
            self.busy -= 1
        if name == "Q" and not self._autocommit:
            self._transaction_in_progress = True
        self.owed.append(answer)
        return self.owed.pop(0)

    async def _answer(self, name: str) -> None:
        try:
            await asyncio.sleep(0)
            if name in self.waits:
                await self._gone.wait()
                if not self.terminated:
                    return
                raise oracle_error(3113, "end-of-file on communication channel")
        except asyncio.CancelledError:
            if self.crosses_breaks and name == "Q":
                return
            if self.unread and name == "Q":
                self.owed += [[("an answer of the cancelled one",)]] * self.unread
                raise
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
        self._verify_connected()
        self.cursors.append(FakeCursor(self))
        return self.cursors[-1]

    async def commit(self) -> None:
        await self.call("COMMIT")
        self._transaction_in_progress = False

    async def rollback(self) -> None:
        await self.call("ROLLBACK")
        self._transaction_in_progress = False

    async def ping(self) -> None:
        await self.call("PING")

    async def close(self) -> None:
        await self.call("LOGOFF")

    def is_healthy(self) -> bool:
        return self.healthy

    def answer_what_waits(self) -> None:
        self._gone.set()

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


async def waiting_after_a_commit(connection: Any) -> None:
    await connection.begin()
    await connection.execute("Q", None)
    await connection.commit()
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
    cost_the_connection: int = 0
    lent_in_a_transaction: list[int] = field(default_factory=list)
    lent_with_a_call: list[int] = field(default_factory=list)
    turns_lost: list[int] = field(default_factory=list)
    swallowed: list[int] = field(default_factory=list)
    never_closed: list[int] = field(default_factory=list)
    reported: list[str] = field(default_factory=list)


async def cancelled_at_every_step(
    call: str,
    times: int,
    answers: bool,
    *,
    empty_pool: bool = False,
    health_checks: bool = False,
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
        grace = 5 if answers else 0.001
        async with opened(health_checks, grace, max_size=1, timeout=10) as (driver, world):
            if empty_pool:
                grow_old(driver, 10_000)
            for raw in world.connections:
                raw.rows = [(1,), (2,)]
                raw.slow_breaks = not answers
            task = asyncio.create_task(run(driver))
            for _ in range(swept.steps):
                await asyncio.sleep(0)
            ended = task.done()
            for _ in range(times):
                task.cancel()
                await asyncio.sleep(0)
            outcome = (await asyncio.gather(task, return_exceptions=True))[0]
            if not ended and not isinstance(outcome, asyncio.CancelledError):
                swept.swallowed.append(swept.steps)
            if isinstance(outcome, Exception):
                raise outcome
            swept.cost_the_connection += world.connections[0].terminated
            async with driver.connection() as connection:
                raw: Any = connection._session and connection._session.raw
                if raw.transaction_in_progress or not raw.autocommit:
                    swept.lent_in_a_transaction.append(swept.steps)
                if raw.busy:
                    swept.lent_with_a_call.append(swept.steps)
            if driver.pool_stats().in_use or driver.pool_stats().waiting:
                swept.turns_lost.append(swept.steps)
        if not all(raw.terminated for raw in world.connections):
            swept.never_closed.append(swept.steps)
        swept.steps += 1
    gc.collect()  # an error that nobody read is reported when its task goes
    await asyncio.sleep(0)
    return swept


async def left_open_by_a_cancelled_open() -> tuple[int, list[int]]:
    """Cancel ``open()`` at every step. How many there are, and those that left a connection open."""
    left, steps, ended = [], 0, False
    while not ended:
        context = opened(min_size=2)
        task = asyncio.create_task(context.__aenter__())
        for _ in range(steps):
            await asyncio.sleep(0)
        ended = task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if ended:
            await context.__aexit__(None, None, None)
        if not all(raw.terminated for raw in context.world.connections):
            left.append(steps)
        steps += 1
    return steps, left


async def left_open_by_a_cancelled_close() -> tuple[int, list[int]]:
    """Cancel ``close()`` at every step until it waits for a connection that is not given back, and while it does."""
    left, steps = [], 12
    for step in range(steps):
        async with opened(min_size=3) as (driver, world):
            borrow = driver.connection()
            await borrow.__aenter__()
            closing = asyncio.create_task(driver.close())
            for _ in range(step):
                await asyncio.sleep(0)
            closing.cancel()
            await asyncio.gather(closing, return_exceptions=True)
            if step and not all(raw.terminated for raw in world.connections):
                left.append(step)
            await borrow.__aexit__(None, None, None)
    return steps, left


def session_sql_of_django() -> tuple[str, ...]:
    """What Django sends to set a new session up."""
    wrapper: Any = DatabaseWrapper(dict(SETTINGS), "session")
    wrapper.connection = mock.MagicMock(version="23.26.0.0.0")
    wrapper.ensure_connection = lambda: None  # it is connected (pytest-django forbids to ask)
    sent: list[str] = []
    cursor = wrapper.connection.cursor.return_value
    cursor.execute.side_effect = lambda sql, *_args: sent.append(sql)
    wrapper.init_connection_state()
    return tuple(sql for sql in sent if sql.startswith("ALTER SESSION"))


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


async def closed_during_the_health_check(driver: OracleDriver, raw: FakeConnection) -> Any:
    """``close()`` while a borrow waits for the answer of its ping, which then comes. What the borrow raises or gives."""

    async def borrow() -> str:
        async with driver.connection():
            return "lent"

    raw.waits.add("PING")
    waiting = asyncio.create_task(borrow())
    await _reached(raw, "PING")
    closing = asyncio.create_task(driver.close())
    await asyncio.sleep(0)
    raw.answer_what_waits()
    async with asyncio.timeout(5):
        await closing
        return (await asyncio.gather(waiting, return_exceptions=True))[0]


async def closed_under_a_call(driver: OracleDriver, raw: FakeConnection) -> tuple[Any, int]:
    """``close()`` while a borrower's call is under way on a connection whose transport does not end it. What the borrower
    gets, and the calls left."""
    borrower = asyncio.create_task(_borrow_and_wait(driver))
    await _reached(raw, "WAIT")
    await driver.close()
    async with asyncio.timeout(5):
        outcome = (await asyncio.gather(borrower, return_exceptions=True))[0]
    return outcome, calls_under_way(driver)


async def _borrow_and_wait(driver: OracleDriver) -> None:
    async with driver.connection() as connection:
        await waiting_statement(connection)


async def abandoned(driver: OracleDriver, raw: FakeConnection) -> int:
    """The coroutine of a caller is closed, not cancelled, while its call is under way. The calls left."""
    async with driver.connection() as connection:
        call = connection.execute("WAIT", None)
        call.send(None)
        await _reached(raw, "WAIT")
        call.close()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    return calls_under_way(driver)


def fail_the_rollback(raw: FakeConnection) -> None:
    raw.fails["ROLLBACK"] = oracle_error(1555)


def hang_the_rollback(raw: FakeConnection) -> None:
    raw.waits.add("ROLLBACK")
    raw.answers_breaks = False


async def refused_by_the_network(**kwargs: Any) -> Any:
    """``connect_async()`` when the kernel gives up."""
    raise TimeoutError("ETIMEDOUT")


async def _stream_with_a_value(connection: Any) -> None:
    async with connection.stream("SELECT %s", [True], 2):
        pass


# Every method that takes parameters, with one that has an input size.
WITH_A_VALUE: dict[str, Callable[[Any], Awaitable[Any]]] = {
    "fetch_all": lambda connection: connection.fetch_all("SELECT %s", [True]),
    "execute": lambda connection: connection.execute("SELECT %s", [True]),
    "execute_many": lambda connection: connection.execute_many("INSERT %s", [[True]]),
    "stream": _stream_with_a_value,
}


async def silent_server(**kwargs: Any) -> Any:
    """``connect_async()`` of a server that accepts the connection and says nothing."""
    await asyncio.Event().wait()


async def wait_for_a_turn(driver: OracleDriver) -> asyncio.Task[Any]:
    """A borrow that waits, because every connection is lent."""
    waiting = asyncio.create_task(driver.connection().__aenter__())
    await asyncio.sleep(0)
    return waiting

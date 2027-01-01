"""``ASYNCOPATION["kill_on_cancel"]`` against scripted asyncmy connections: ``KillEnv`` drives the driver's
``Killer`` without a server. The live scenarios are in ``mysql_kill_live``."""

from __future__ import annotations

import asyncio
import contextvars
import gc
import logging
import time
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any
from unittest import mock

import asyncmy.pool

from asyncopation.drivers.mysql import driver as driver_module
from asyncopation.drivers.mysql import kill
from tests.support.aio import wait_until
from tests.support.mysql_driver_drift import offline_my_driver
from tests.support.mysql_fakes import FakePool, asyncmy_error, lost_connection, use_pool

LOGGER = "asyncopation.drivers.mysql"
REQUEST_VARIABLE: contextvars.ContextVar[str] = contextvars.ContextVar("request", default="none")
STARTED = 1_000


@dataclass(frozen=True)
class FakeServer:
    """What a session reads about its server."""

    name: str = "a"
    started: int = STARTED


class FakeSession:
    """The corner of an asyncmy connection the killer touches."""

    def __init__(
        self,
        thread_id: int,
        server: FakeServer | None = None,
        *,
        handshake: int | None = None,
        reading_fails: BaseException | None = None,
        no_row: bool = False,
        kills: list[Any] | None = None,
    ) -> None:
        self.connected = True
        self._stream_broken = False  # as asyncmy's pool reads it
        self.last_usage = 0.0
        self.reads = 0
        self.sent: list[str] = []
        self.context = contextvars.copy_context()
        self._thread_id = thread_id
        self._handshake = thread_id if handshake is None else handshake
        self._server = server or FakeServer()
        self._reading_fails = reading_fails
        self._no_row = no_row
        self.quit = False
        self._kills = list(kills or [])

    def thread_id(self) -> int:
        return self._handshake

    def cursor(self) -> Any:
        return self

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    async def execute(self, sql: str) -> None:
        self.reads += 1
        await self._answer(self._reading_fails)

    async def fetchone(self) -> tuple[Any, ...] | None:
        if self._no_row:
            return None
        return self._thread_id, self._server.name, self._server.started

    async def query(self, sql: str) -> None:
        self.sent.append(sql)
        await self._answer(self._kills.pop(0) if self._kills else None)

    async def _answer(self, outcome: Any) -> None:
        """``"hang"`` never answers; an event loses the connection once it is set; ``CLOSED_WITH`` is an error that closed the connection. asyncmy
        leaves one the server closed (2013) as it is."""
        await asyncio.sleep(0)
        if isinstance(outcome, asyncio.Event):
            await outcome.wait()
            outcome = lost_connection()
        if outcome == "hang":
            try:
                await asyncio.Event().wait()
            finally:
                self.connected = False
        if isinstance(outcome, BaseException):
            self.connected = outcome.args != CLOSED_WITH
            raise outcome

    def close(self) -> None:
        self.connected = False

    async def connect(self) -> None:
        self.connected = True

    async def ensure_closed(self) -> None:
        self.quit = self.connected
        self.connected = False

    def get_transaction_status(self) -> bool:
        return False


CLOSED_WITH = (1158, "Got an error reading communication packets")
NO_SUCH_THREAD = (1094, "Unknown thread id: 7")
NOT_OWNER = (1095, "You are not owner of thread 7")


def server_error(*args: Any) -> BaseException:
    return asyncmy_error("OperationalError", *args)


@dataclass
class KillEnv:
    """A driver whose killer connects to ``killers``, one per connection it opens."""

    driver: Any
    killers: list[Any]
    opened: list[FakeSession] = field(default_factory=list)
    connect_kwargs: list[dict[str, Any]] = field(default_factory=list)
    may_connect: asyncio.Event = field(default_factory=asyncio.Event)

    async def connect(self, **kwargs: Any) -> FakeSession:
        self.connect_kwargs.append(kwargs)
        await self.may_connect.wait()
        session = self.killers.pop(0)
        if isinstance(session, BaseException):
            raise session
        session.context = contextvars.copy_context()
        self.opened.append(session)
        return session

    @property
    def killer(self) -> Any:
        return self.driver._killer

    def serve(self, *raws: Any) -> FakePool:
        pool = FakePool(list(raws))
        use_pool(self.driver, pool)
        return pool

    async def drop(self, *raws: Any) -> list[bool]:
        """Borrow each connection and close it while borrowed, as a cancel does; whether a KILL was
        queued for it."""
        queued = []
        for raw in raws:
            self.serve(raw)
            async with self.driver.connection():
                raw.close()
                before = len(self.killer._pending)
            queued.append(len(self.killer._pending) > before)
        return queued

    async def settle(self) -> None:
        async with asyncio.timeout(5):
            await self.killer._queue.join()

    @property
    def sent(self) -> list[str]:
        return [sql for session in self.opened for sql in session.sent]


@asynccontextmanager
async def kill_env(*killers: Any, max_size: int = 4) -> AsyncGenerator[KillEnv]:
    options = {"kill_on_cancel": True, "pool": {"max_size": max_size}}
    driver = offline_my_driver(None, ASYNCOPATION=options)
    env = KillEnv(driver, list(killers))
    env.may_connect.set()
    with mock.patch.object(kill.asyncmy, "connect", env.connect):
        driver._killer = kill.Killer(driver._config, is_mariadb=False)
        driver._killer.start()
        try:
            yield env
        finally:
            if driver._killer is not None:
                await driver._killer.close(1.0)


@dataclass(frozen=True)
class Killed:
    queued: list[bool]
    sent: list[str]
    """Every KILL sent, over all connections of the killer."""
    connections: int
    """Connections the killer opened."""
    kept: list[bool]
    """Which of them were still open once the KILLs were done."""


async def drop_connections(*raws: Any, killers: list[Any], at_once: bool = False) -> Killed:
    """Drop ``raws`` one after another, each KILL done before the next drop (or all ``at_once``)."""
    async with kill_env(*killers) as env:
        queued: list[bool] = []
        for raw in raws:
            queued += await env.drop(raw)
            if not at_once:
                await env.settle()
        await env.settle()
        kept = [session.connected for session in env.opened]
        return Killed(queued, env.sent, len(env.opened), kept)


async def drop_more_than_the_queue_holds() -> tuple[list[bool], list[str]]:
    """Four connections dropped while the worker connects for the first, with room for two more."""
    async with kill_env(FakeSession(99), max_size=2) as env:
        env.may_connect.clear()
        queued = await env.drop(*(FakeSession(n) for n in range(1, 5)))
        env.may_connect.set()
        await env.settle()
        return queued, env.sent


async def behind_a_proxy() -> tuple[list[bool], int, list[str]]:
    """The first connection's handshake id is not its ``CONNECTION_ID()``; the second one's is."""
    second = FakeSession(8)
    async with kill_env(FakeSession(99)) as env:
        queued = await env.drop(FakeSession(7, handshake=70), second)
        await env.settle()
        return queued, second.reads, env.sent


async def connections_opened_once_the_option_is_off() -> tuple[int, list[str]]:
    """The worker's connection is lost during the KILL of session 6. Before that, a borrow turned the
    option off while the KILL of session 7 waited."""
    lost = asyncio.Event()
    async with kill_env(FakeSession(98, kills=[None, lost]), FakeSession(99)) as env:
        await env.drop(FakeSession(5))
        await env.settle()
        await env.drop(FakeSession(6), FakeSession(7), FakeSession(8, handshake=80))

        async def killing_6() -> bool:
            return len(env.sent) == 2

        await wait_until(killing_6)
        lost.set()
        await env.settle()
        return len(env.opened), env.sent


async def turned_off_with_a_kill_queued() -> list[str]:
    """A connection behind a proxy is borrowed while the KILL of an earlier one waits."""
    async with kill_env(FakeSession(99)) as env:
        env.may_connect.clear()
        await env.drop(FakeSession(7), FakeSession(8, handshake=80))
        env.may_connect.set()
        await env.settle()
        return env.sent


async def kills_asked_for_by_borrows_that_end_well() -> tuple[int, list[str], bool]:
    """A connection is borrowed twice and stays open: the KILLs queued, those sent, and whether the
    connection is still open."""
    raw = FakeSession(7)
    async with kill_env(FakeSession(99)) as env:
        env.serve(raw, raw)
        queued = 0
        for _ in range(2):
            async with env.driver.connection():
                pass
            queued += len(env.killer._pending)
        await env.settle()
        return queued, env.sent, raw.connected


async def reads_of_a_connection_borrowed_twice(
    reading_fails: BaseException | None = None, *, no_row: bool = False
) -> int:
    raw = FakeSession(7, reading_fails=reading_fails, no_row=no_row)
    async with kill_env() as env:
        env.serve(raw, raw)
        async with env.driver.connection():
            pass
        async with env.driver.connection():
            pass
    return raw.reads


@dataclass(frozen=True)
class Interrupted:
    served: Any
    released: list[Any]
    connected: list[bool]
    reads: list[int]
    cancelled: bool


async def borrow_when_the_first_connection_is_lost_while_read() -> Interrupted:
    raws = [FakeSession(7, reading_fails=lost_connection()), FakeSession(8)]
    async with kill_env() as env:
        pool = env.serve(*raws)
        async with env.driver.connection() as connection:
            served = connection._raw
        connected = [raw.connected for raw in raws]
        return Interrupted(
            raws.index(served),
            [raws.index(raw) for raw in pool.released],
            connected,
            [raw.reads for raw in raws],
            False,
        )


async def borrow_cancelled_while_read() -> Interrupted:
    raw: Any = FakeSession(7, reading_fails="hang")  # ty: ignore[invalid-argument-type]
    async with kill_env() as env:
        pool = env.serve(raw)

        async def borrow() -> None:
            async with env.driver.connection():
                pass

        task = asyncio.create_task(borrow())

        async def reading() -> bool:
            return raw.reads == 1

        await wait_until(reading)
        task.cancel()
        await asyncio.wait([task])
        return Interrupted(
            None, [0 for _ in pool.released], [raw.connected], [raw.reads], task.cancelled()
        )


async def first_killer(what: str) -> Any:
    """``"init_command"``: that argument of the killer's connect; ``"context"``: the value the worker
    sees of a variable the task that opened the driver had set."""
    token = REQUEST_VARIABLE.set("the opener's")
    try:
        async with kill_env(FakeSession(99)) as env:
            await env.drop(FakeSession(7))
            await env.settle()
            seen = {
                "init_command": env.connect_kwargs[0]["init_command"],
                "context": env.opened[0].context.get(REQUEST_VARIABLE, "none"),
            }
            return seen[what]
    finally:
        REQUEST_VARIABLE.reset(token)


@dataclass(frozen=True)
class Closed:
    sent: list[str]
    elapsed: float
    worker_done: bool
    connected: list[bool]
    quit: list[bool]
    queued_afterwards: bool


async def close_with_a_queued_kill(outcome: Any = None) -> Closed:
    """The driver is closed right after a connection was dropped; ``outcome`` answers the KILL."""
    late = FakeSession(8)
    async with kill_env(FakeSession(99, kills=[outcome])) as env:
        with mock.patch.object(driver_module, "_CLOSE_TIMEOUT", 0.2):
            killer = env.killer
            worker = killer._worker
            await env.drop(FakeSession(7))
            killer._sessions[late] = kill.Session(8, "a", STARTED)
            use_pool(env.driver, _ClosablePool())
            started = time.monotonic()
            await env.driver.close()
            elapsed = time.monotonic() - started
        return Closed(
            env.sent,
            elapsed,
            worker.done(),
            [session.connected for session in env.opened],
            [session.quit for session in env.opened],
            killer.request(late),
        )


class SlowToClose(FakeSession):
    """An idle connection whose close hangs."""

    async def ensure_closed(self) -> None:
        await asyncio.Event().wait()


async def close_while_borrowed() -> tuple[list[str], bool]:
    """``close()`` gives up on a connection whose borrow goes on, in asyncmy's own pool, and on idle ones
    that are slow to close: the KILLs, and whether the borrow was still on when ``close()`` returned."""
    raw = FakeSession(7)
    idle = [SlowToClose(8), FakeSession(9)]
    async with kill_env(FakeSession(99)) as env:
        pool: Any = asyncmy.pool.Pool(0, 3, pool_recycle=-1)
        pool._free.append(raw)
        use_pool(env.driver, pool, max_size=3)
        borrowed, stop = asyncio.Event(), asyncio.Event()

        async def borrow() -> None:
            async with env.driver.connection():
                borrowed.set()
                await stop.wait()

        task = asyncio.create_task(borrow())
        await borrowed.wait()
        for known in idle:
            await env.killer.learn(known)
        pool._free.extend(idle)
        with mock.patch.object(driver_module, "_CLOSE_TIMEOUT", 0.2):
            await env.driver.close()
        still_on = not task.done()
        stop.set()
        await task
        return env.sent, still_on


class _ClosablePool:
    def close(self) -> None:
        return None

    async def wait_closed(self) -> None:
        return None


def loop_ends_without_a_close() -> tuple[list[bool], list[str]]:
    """``asyncio.run`` returns while the driver is open: which connections of the killer are still
    open, and what the loop reported."""
    reported: list[str] = []
    opened: list[FakeSession] = []

    async def main() -> None:
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _, context: reported.append(context["message"]))
        manager = kill_env(FakeSession(99))
        env = await manager.__aenter__()
        await env.drop(FakeSession(7))
        await env.settle()
        opened.extend(env.opened)
        env.driver._killer = None  # nobody closes it

    asyncio.run(main())
    gc.collect()
    return [session.connected for session in opened], reported


@contextmanager
def short_kill_timeout() -> Generator[None]:
    with mock.patch.object(kill, "_KILL_TIMEOUT", 0.05):
        yield


def messages(caplog: Any, level: int) -> list[str]:
    """The driver's log messages of ``level``."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == LOGGER and record.levelno == level
    ]


WARNING, DEBUG = logging.WARNING, logging.DEBUG

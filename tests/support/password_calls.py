"""Support for what ends a call of the password function, and where its result could be shown (ADR-0027)."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import sys
import time
from collections import UserDict
from collections.abc import AsyncGenerator, Generator, Mapping
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

from asyncopation.connection.password_logs import install_password_log_filter
from asyncopation.drivers.passwords import PasswordCallError, PasswordFunction, interrupted_call
from tests.support.passwords import RecordingPassword

MYSQL_ENGINE = "django.db.backends.mysql"


class SwallowingPassword:
    """A password function that catches its cancellation, and then returns or raises."""

    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.started = asyncio.Event()
        self.swallowed = False

    async def __call__(self, alias: str) -> str:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.swallowed = True
            if self.error is not None:
                raise self.error from None
        return "late-password"


async def outcome_of_a_call(password: PasswordFunction) -> BaseException | str:
    """What the call gives: its result, or the error that it carries."""
    try:
        return await password()
    except PasswordCallError as exc:
        return exc.error or exc


async def outcome_of_a_cancelled_call(function: SwallowingPassword) -> BaseException | str:
    """What a task ends with that is cancelled while it waits for ``function``."""
    task = asyncio.create_task(PasswordFunction("default", function, timeout=10.0)())
    await function.started.wait()
    task.cancel()
    try:
        return await task
    except asyncio.CancelledError as exc:
        return exc


async def cause_under_an_outer_deadline(function: SwallowingPassword) -> BaseException | None:
    """The named timeout behind the ``TimeoutError`` of a deadline around the call, which has a longer one."""
    try:
        async with asyncio.timeout(0.01):
            await PasswordFunction("default", function, timeout=5.0)()
    except TimeoutError as exc:
        return interrupted_call(exc)
    raise AssertionError("the outer deadline must end the call")


@dataclass(frozen=True)
class StoppedCall:
    carried: BaseException | None
    refused: BaseException | None
    calls: int
    cancelled: bool
    last_error: BaseException | None


async def stopped_call(function: Any) -> StoppedCall:
    """``stop()`` while a call waits, and one more call after it."""
    password = PasswordFunction("default", function, timeout=30.0)
    task = asyncio.create_task(password())
    await function.started.wait()
    password.stop()
    done, _pending = await asyncio.wait([task], timeout=1.0)
    first = task.exception() if done else None
    second = await _error_of(password)
    return StoppedCall(
        getattr(first, "error", None),
        second,
        len(function.calls),
        function.cancelled.is_set(),
        password.last_error,
    )


async def _error_of(password: PasswordFunction) -> BaseException | None:
    try:
        await password()
    except PasswordCallError as exc:
        return exc.error
    return None


@dataclass(frozen=True)
class ClosedPool:
    seconds: float
    tasks_left: list[str]


async def pool_closed_during_a_call(function: Any, *, failed_startup: bool) -> ClosedPool:
    """Close psycopg's pool while its worker waits for the password: by ``driver.close()``, or as a failed startup."""
    from psycopg_pool import AsyncConnectionPool

    from asyncopation.drivers.postgresql import driver as driver_module
    from tests.support.drivers.drift import drift_settings

    driver = driver_module.PostgresDriver.from_settings(
        "default",
        {**drift_settings("db", None), "ASYNCOPATION": {"password": function}},
        use_tz=True,
        time_zone="UTC",
    )
    password = driver._password_function()
    assert password is not None
    before = asyncio.all_tasks()
    pool = AsyncConnectionPool(
        "", kwargs=functools.partial(driver._connection_kwargs, password), min_size=1, open=False
    )
    await pool.open(wait=False)
    await function.started.wait()
    started = time.perf_counter()
    if failed_startup:
        await driver_module._close_failed_pool(pool, password)
    else:
        driver._pool, driver._password = pool, password
        await driver.close()
    seconds = time.perf_counter() - started
    left = [task.get_name() for task in asyncio.all_tasks() - before if not task.done()]
    return ClosedPool(seconds, left)


def traced(error: Exception) -> Exception:
    """``error`` with a traceback."""
    try:
        raise error
    except type(error):
        return error


# As a module of the library, since only the frames of the library lose their variables. The error of the login comes
# from another one that was not named as its cause.
_REFUSING_LIBRARY = """
import asyncio

async def refuse(**kwargs):
    await asyncio.sleep(0)
    try:
        await send(kwargs["password"])
    except ConnectionError:
        raise Refused("login refused")

async def send(data):
    raise ConnectionError("closed by the server")
"""


def _refusing(module: str, error: type[Exception]) -> Any:
    namespace: dict[str, Any] = {"__name__": module, "Refused": error}
    exec(_REFUSING_LIBRARY, namespace)
    return namespace["refuse"]


async def _report_of(attempt: Any) -> str:
    """The HTML report of Django for the error of ``attempt()``, with the variables of every frame."""
    from django.views.debug import ExceptionReporter

    try:
        await attempt()
    except Exception:
        return ExceptionReporter(None, *sys.exc_info()).get_traceback_html()
    raise AssertionError("the login must be refused")


async def report_of_a_refused_oracle_login(settings: Mapping[str, Any]) -> str:
    from asyncopation.drivers.oracle import driver as driver_module

    driver = driver_module.OracleDriver.from_settings("default", dict(settings), use_tz=True)
    del settings  # this frame is in the report
    refuse = _refusing("oracledb.fake", driver_module.oracledb.DatabaseError)
    with mock.patch.object(driver_module.oracledb, "connect_async", refuse):
        return await _report_of(driver.open)


_SECRET = b"se-cret"  # not written in a frame's line of code, which a report shows too


class _TlsPeer:
    """The connection that asyncmy's ``auth.py`` gets, over TLS: the password is sent as it is."""

    _secure = True

    def __init__(self, answer: Any) -> None:
        self._password = _SECRET
        self.read_packet = answer

    def write_packet(self, data: bytes) -> None:
        return None


async def _log_in(answer: Any) -> Any:
    from asyncmy import auth

    return await auth.sha256_password_auth(_TlsPeer(answer), None)


async def report_of_a_wrong_setting(environment: Any) -> str:
    """For the first open of a database whose settings are refused when they are read."""
    from asyncopation.connection import configure
    from asyncopation.connection.lifecycle import ensure_driver

    environment.override(
        "default", ENGINE=MYSQL_ENGINE, PASSWORD=_SECRET.decode(), OPTIONS={"unknown": 1}
    )
    del environment
    configure()

    async def attempt() -> None:
        await ensure_driver("default")

    return await _report_of(attempt)


async def report_of_refused_pool_sizes(settings: Mapping[str, Any]) -> str:
    """psycopg_pool refuses them itself, when it has the arguments of the connections already."""
    sizes = {"OPTIONS": {"pool": {"min_size": 2, "max_size": 1}}}
    driver = _driver_of("postgresql", {**settings, **sizes})
    del settings
    return await _report_of(driver.open)


async def report_of_a_failed_login(
    kind: str, how: str, settings: Mapping[str, Any], end: str
) -> str:
    """The real library of ``kind`` against a server that is not there (``end="refused"``), or that accepts the
    connection and never answers, under a deadline of the project (``end="deadline"``)."""
    driver = _driver_of(kind, settings)
    del settings
    async with silent_port() as port:
        _point_to(driver, port if end == "deadline" else 1)
        if how == "pool":
            driver._probe = _probed
        if how == "connection-class":
            driver._config.pool_kwargs["connection_class"] = _project_connection_class()

        async def attempt() -> None:
            async with asyncio.timeout(0.2 if end == "deadline" else 5):
                await driver.open()

        return await _report_of(attempt)


@dataclass(frozen=True)
class ClosedBorrow:
    seconds: float
    error: BaseException | None
    logins: int


async def borrow_closed_during_a_call(kind: str) -> ClosedBorrow:
    """``driver.close()`` while a borrow of MySQL or Oracle waits for the password of a new connection."""
    from asyncopation.drivers.oracle import driver as oracle_driver
    from tests.support.oracle_fakes import World

    function = RecordingPassword("pw")
    function.hang_from_call = (
        1 if kind == "mysql" else 2
    )  # the first connection of MySQL is left out
    pool = {"min_size": 0, "max_size": 1, "timeout": 30}
    world = World()
    driver = _driver_of(kind, {"ASYNCOPATION": {"password": function, "pool": pool}})
    driver._probe = _probed
    async with silent_port() as port:
        _point_to(driver, port)
        with mock.patch.object(oracle_driver.oracledb, "connect_async", world.connect):
            await driver.open()
            opened = len(world.connections)
            borrow = asyncio.create_task(driver.connection().__aenter__())
            await function.hang_started.wait()
            started = time.perf_counter()
            await driver.close()
            await asyncio.wait([borrow], timeout=5.0)
            seconds = time.perf_counter() - started
    return ClosedBorrow(seconds, borrow.exception(), len(world.connections) - opened)


def _project_connection_class() -> Any:
    import psycopg

    class ProjectConnection(psycopg.AsyncConnection):
        @classmethod
        async def connect(cls, conninfo: str = "", **kwargs: Any) -> Any:
            return await super().connect(conninfo, **kwargs)

    return ProjectConnection


async def _probed(password: Any) -> Any:
    """The first connection was fine: the next one is of the pool."""
    from asyncopation.drivers.mysql.server_data import MySQLServerData

    return MySQLServerData("8.4.0", "", "InnoDB", False, False, True)


@contextlib.asynccontextmanager
async def silent_port() -> AsyncGenerator[int]:
    async def ignore(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read()
        writer.close()

    server = await asyncio.start_server(ignore, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()


def _driver_of(kind: str, settings: Mapping[str, Any]) -> Any:
    from asyncopation.drivers.mysql import MySQLDriver
    from asyncopation.drivers.oracle import OracleDriver
    from asyncopation.drivers.postgresql import PostgresDriver
    from tests.support.drivers.drift import drift_settings
    from tests.support.mysql_driver_drift import my_drift_settings
    from tests.support.oracle_fakes import SETTINGS

    if kind == "oracle":
        return OracleDriver.from_settings("default", {**SETTINGS, **settings}, use_tz=True)
    driver, base = (
        (MySQLDriver, my_drift_settings(None))
        if kind == "mysql"
        else (PostgresDriver, drift_settings("db", None))
    )
    return driver.from_settings("default", {**base, **settings}, use_tz=True, time_zone="UTC")


def _point_to(driver: Any, port: int) -> None:
    address = {"host": "127.0.0.1", "port": port}
    if "dsn" in driver._config.conn_kwargs:
        address = {"dsn": f"127.0.0.1:{port}/service"}
    driver._config.conn_kwargs.update(address)


async def _access_denied() -> Any:
    from asyncmy.errors import OperationalError

    raise OperationalError(1045, "Access denied")


class _LoginPool:
    """A pool that logs in for every borrow."""

    size = freesize = 0

    def __init__(self, answer: Any) -> None:
        self._answer = answer

    async def acquire(self) -> Any:
        return await _log_in(self._answer)


async def report_of_a_refused_mysql_login(where: str) -> str:
    """For the first connection, or for a borrow that opens one and is refused or waits until its timeout."""
    from asyncopation.drivers.mysql import driver as driver_module
    from tests.support.mysql_fakes import offline_my_driver, use_pool

    driver = offline_my_driver(
        None, ASYNCOPATION={"pool": {"min_size": 0, "max_size": 1, "timeout": 0.05}}
    )
    if where == "first-connection":

        class RefusingConnection:
            def __init__(self, **kwargs: Any) -> None:
                del kwargs

            async def connect(self) -> None:
                await _log_in(_access_denied)

            def close(self) -> None:
                return None

        with mock.patch.object(driver_module.asyncmy.connection, "Connection", RefusingConnection):
            return await _report_of(driver.open)
    use_pool(
        driver,
        _LoginPool(_access_denied if where == "borrow" else asyncio.Event().wait),
        max_size=1,
    )
    return await _report_of(driver.connection().__aenter__)


@contextlib.contextmanager
def plain_logging() -> Generator[None]:
    """Python's own record factory and ``makeLogRecord()``, and what was there put back at the end."""
    factory, make = logging.getLogRecordFactory(), logging.makeLogRecord
    logging.setLogRecordFactory(logging.LogRecord)
    logging.makeLogRecord = cast(Any, _original_make_log_record)
    try:
        yield
    finally:
        logging.setLogRecordFactory(factory)
        logging.makeLogRecord = make


@contextlib.contextmanager
def factory_that_adds(error: BaseException, *, ours_around: bool = False) -> Generator[None]:
    """A record factory around the one in place, as of a library, that adds ``error`` to every record.
    ``ours_around``: ours is then installed again around it, as ``get_asgi_application()`` does."""
    found: Any = logging.getLogRecordFactory()

    def adding(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = found(*args, **kwargs)
        record.exc_info = (type(error), error, error.__traceback__)
        return record

    logging.setLogRecordFactory(adding)
    try:
        if ours_around:
            install_password_log_filter()
        yield
    finally:
        logging.setLogRecordFactory(found)


def error_adding_filter(error: BaseException) -> logging.Filter:
    """A filter of a project's logger that gives every record ``error``."""

    class Adding(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            record.exc_info = (type(error), error, error.__traceback__)
            return True

    return Adding()


def _original_make_log_record(dict: Mapping[str, object]) -> logging.LogRecord:
    record = logging.LogRecord("", 0, "", 0, "", (), None)
    record.__dict__.update(dict)
    return record


def depth_after_borrowed_factories(times: int) -> int:
    """How many wrappers a record goes through that it did not before a library replaced the factory for a while,
    ``times`` times."""
    from asyncopation.connection.password_logs import install_password_log_filter

    install_password_log_filter()
    before = _wrappers_around(logging.getLogRecordFactory())
    for _ in range(times):
        found: Any = logging.getLogRecordFactory()
        logging.setLogRecordFactory(lambda *args, _found=found, **kw: _found(*args, **kw))
        install_password_log_filter()
        logging.setLogRecordFactory(found)
        install_password_log_filter()
    return _wrappers_around(logging.getLogRecordFactory()) - before


def _wrappers_around(factory: Any) -> int:
    depth = 0
    while hasattr(factory, "__wrapped__"):
        factory = factory.__wrapped__
        depth += 1
    return depth


class CountingMapping(dict[str, str]):
    """A mapping that counts how often its keys are read."""

    reads = 0

    def keys(self) -> Any:
        self.reads += 1
        return super().keys()


class PermissiveError(Exception):
    """An error with an answer for every attribute, as a proxy has."""

    def __getattr__(self, name: str) -> bool:
        return True


class KeepsItsTraceback(Exception):
    """An error that does not give up its traceback."""

    def with_traceback(self, tb: Any) -> Any:
        return self


class SlowToNotice:
    """A password function that has passed its deadline before the event loop can say so."""

    async def __call__(self, alias: str) -> str:
        end = time.perf_counter() + 0.02
        while time.perf_counter() < end:  # as slow code of the function would
            pass
        await asyncio.sleep(0)
        return "late-password"


async def result_after_stop() -> BaseException | str:
    """What a call gives whose function was woken up with a password right before ``stop()``."""
    function = RecordingPassword("pw")
    function.hang = True
    password = PasswordFunction("default", function, timeout=30.0)
    task = asyncio.create_task(outcome_of_a_call(password))
    await function.started.wait()
    function.release.set()
    password.stop()
    return await task


@dataclass(eq=True)
class UnhashableFactory:
    """A log record factory that is no function and cannot be hashed."""

    made: int = 0

    def __call__(self, *args: Any, **kwargs: Any) -> logging.LogRecord:
        self.made += 1
        return logging.LogRecord(*args, **kwargs)


class CountingUserDict(UserDict[str, str]):
    """A mapping of the project's own that counts how often its keys are read."""

    reads = 0

    def keys(self) -> Any:
        self.reads += 1
        return super().keys()


def observer_that_fails_beside(error: BaseException) -> None:
    """An observer raises while ``error`` is being handled, as in a request that falls back to another query."""
    from asyncopation.connection import hooks

    event: Any = SimpleNamespace(name="query_finished")

    def observer(event: Any) -> None:
        raise LookupError("observer bug")

    with hooks.observe(observer):
        try:
            raise error
        except type(error):
            hooks._emit(hooks._scoped.get(), event, event)

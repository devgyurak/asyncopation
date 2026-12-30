"""Support for what ends a call of the password function, and where its result could be shown (ADR-0027)."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import sys
import time
from collections.abc import Generator, Mapping
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

from asyncopation.drivers.passwords import PasswordCallError, PasswordFunction, interrupted_call


class SwallowingPassword:
    """A password function that catches its cancellation, and then returns or raises."""

    def __init__(self, error: Exception | None = None) -> None:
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
    await asyncio.wait([task])
    return asyncio.CancelledError() if task.cancelled() else task.exception() or task.result()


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


async def report_of_a_refused_oracle_login(settings: Mapping[str, Any]) -> str:
    """The HTML report of Django for a login that python-oracledb refuses, with the variables of every frame."""
    from django.views.debug import ExceptionReporter

    from asyncopation.drivers.oracle import driver as driver_module

    async def refuse(**kwargs: Any) -> Any:
        await asyncio.sleep(0)
        raise driver_module.oracledb.DatabaseError("ORA-01017: refused")

    driver = driver_module.OracleDriver.from_settings("default", dict(settings), use_tz=True)
    del settings  # this frame is in the report
    with mock.patch.object(driver_module.oracledb, "connect_async", refuse):
        try:
            await driver.open()
        except Exception:
            return ExceptionReporter(None, *sys.exc_info()).get_traceback_html()
    raise AssertionError("the login must be refused")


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

    def __getattr__(self, name: str) -> str:
        return f"<{name}>"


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

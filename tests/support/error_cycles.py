"""Whether a driver's error translation keeps the frames of the error it raises alive (no database:
see ``tests/support/error_lifetime.py`` for the live scenarios)."""

from __future__ import annotations

import gc
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from types import SimpleNamespace
from typing import Any, NoReturn
from unittest.mock import AsyncMock, Mock, patch

import asyncmy.errors
import psycopg
import psycopg_pool

from asyncopation.drivers.errors import raise_mapped
from asyncopation.drivers.mysql.driver import _raise_acquire_error
from asyncopation.drivers.mysql.errors import raise_translated
from asyncopation.drivers.postgresql.driver import _raise_connect_error


class _Marker:
    __slots__ = ("__weakref__",)


# Partials, not functions of this module: a wrapper's frame would keep the error itself.
_psycopg: Any = partial(raise_mapped, dbapi=psycopg)
_asyncmy_acquire: Any = partial(_raise_acquire_error, alias="default")


def _attempt() -> None:
    raise psycopg.OperationalError("down")


def _kept_by_the_library() -> NoReturn:
    """psycopg's ``connect()``: a local of its own frame keeps the error of every attempt, and it
    raises another one."""
    conn_errors: list[psycopg.Error] = []
    for _ in range(2):
        try:
            _attempt()
        except psycopg.Error as exc:
            conn_errors.append(exc)
    last_ex = type(conn_errors[-1])("down twice")
    raise last_ex


def _replaced_by_the_library() -> NoReturn:
    """psycopg_pool's ``getconn()``: the pool's queue keeps the timeout the raised one replaced."""
    try:
        raise psycopg_pool.PoolTimeout("this attempt")
    except psycopg_pool.PoolTimeout as exc:
        QUEUE.append(exc)
        raise psycopg_pool.PoolTimeout("all attempts") from None


QUEUE: list[BaseException] = []  # what the pool keeps, emptied after each run


TRANSLATIONS: dict[str, tuple[Callable[[BaseException], NoReturn], Callable[[], BaseException]]] = {
    "psycopg": (_psycopg, lambda: psycopg.errors.UniqueViolation("dup")),
    "psycopg-kept-by-the-library": (
        _raise_connect_error,
        _kept_by_the_library,
    ),
    "psycopg-replaced-by-the-library": (
        _raise_connect_error,
        _replaced_by_the_library,
    ),
    "psycopg-foreign": (_psycopg, lambda: ValueError("x")),
    "psycopg-connect-foreign": (_raise_connect_error, lambda: ValueError("x")),
    "asyncmy": (raise_translated, lambda: asyncmy.errors.OperationalError(1213, "deadlock")),
    "asyncmy-remapped": (raise_translated, lambda: asyncmy.errors.OperationalError(1048, "null")),
    "asyncmy-foreign": (raise_translated, lambda: ValueError("x")),
    "asyncmy-cryptography": (raise_translated, lambda: RuntimeError("'cryptography' is required")),
    "asyncmy-acquire": (_asyncmy_acquire, lambda: asyncmy.errors.OperationalError(2003, "down")),
    "asyncmy-acquire-foreign": (_asyncmy_acquire, lambda: ValueError("x")),
    "asyncmy-pool-closed": (_asyncmy_acquire, lambda: RuntimeError("closing pool")),
}


def traced(exc: BaseException) -> BaseException:
    """``exc`` with a traceback: raised and caught in this frame."""
    try:
        raise exc
    except BaseException as raised:
        return raised


def caused(exc: BaseException, cause: BaseException) -> BaseException:
    """``exc`` raised from ``cause``, both with a traceback."""
    try:
        raise exc from traced(cause)
    except BaseException as raised:
        return raised


def replacing(exc: BaseException, handled: BaseException) -> BaseException:
    """``exc`` raised ``from None`` while ``handled`` is being handled."""
    try:
        try:
            raise handled
        except type(handled):
            raise exc from None
    except BaseException as raised:
        return raised


def translated(name: str) -> BaseException:
    """What ``TRANSLATIONS[name]`` raises."""
    translate, build = TRANSLATIONS[name]
    try:
        try:
            raise build()
        except Exception as exc:
            translate(exc)
    except Exception as raised:
        return raised


def _raise_translated_in_a_frame(name: str, refs: list[weakref.ref[_Marker]]) -> None:
    """The shape of every driver call: the library raises, the ``except`` clause translates."""
    translate, build = TRANSLATIONS[name]
    marker = _Marker()
    refs.append(weakref.ref(marker))
    try:
        raise LookupError("the caller's own")
    except LookupError:  # what is being handled is the context of every error raised here
        try:
            raise build()
        except Exception as exc:
            translate(exc)


def dropped_error_keeps_its_frames(name: str) -> bool:
    """With the cyclic GC off, does the failing frame outlive the translated error?"""
    refs: list[weakref.ref[_Marker]] = []
    gc.collect()
    gc.disable()
    try:
        try:
            _raise_translated_in_a_frame(name, refs)
        except Exception:
            pass
        else:
            raise AssertionError(f"{name} swallowed the error")
        return refs[0]() is not None
    finally:
        QUEUE.clear()
        gc.enable()
        gc.collect()


# --------------------------------------------------------------------------- a connection's `_fail`
def _postgres_connection() -> Any:
    from asyncopation.drivers.postgresql.connection import PostgresConnection

    raw: Any = SimpleNamespace(broken=False, closed=False)
    return PostgresConnection(raw, server_side_binding=False, server_side_cursors=False)


def _mysql_connection() -> Any:
    from asyncopation.drivers.mysql.connection import MySQLConnection
    from tests.support.mysql_fakes import FakeRaw

    raw: Any = FakeRaw()
    return MySQLConnection(raw, server_side_cursors=False)


CONNECTIONS: dict[str, Callable[[], Any]] = {
    "postgresql": _postgres_connection,
    "mysql": _mysql_connection,
}


async def _fail_in_a_frame(vendor: str, refs: list[weakref.ref[_Marker]]) -> None:
    marker = _Marker()
    refs.append(weakref.ref(marker))
    connection = CONNECTIONS[vendor]()
    try:
        raise ValueError("no database error: raised unchanged")
    except Exception as exc:
        await connection._fail(exc)


async def foreign_error_of_fail_keeps_its_frames(vendor: str) -> bool:
    """``dropped_error_keeps_its_frames`` for an error `_fail` passes on unchanged."""
    refs: list[weakref.ref[_Marker]] = []
    gc.collect()
    gc.disable()
    try:
        try:
            await _fail_in_a_frame(vendor, refs)
        except ValueError:
            pass
        else:
            raise AssertionError("_fail swallowed the error")
        return refs[0]() is not None
    finally:
        gc.enable()
        gc.collect()


# --------------------------------------------------------------------------- open()
@dataclass(frozen=True)
class FailedOpen:
    error: BaseException
    pool_closed: int
    """How often ``open()`` closed the pool it had made."""
    usable: bool
    """Whether the driver kept a pool."""


async def _error_of(driver: Any) -> BaseException:
    try:
        await driver.open()
    except BaseException as exc:
        return exc
    raise AssertionError("open() raised nothing")


async def postgres_open_with_a_failing_pool(exc: BaseException) -> FailedOpen:
    """``PostgresDriver.open()`` whose probe works and whose pool does not open (no database)."""
    from psycopg_pool import AsyncConnectionPool

    from tests.support.drivers import offline_driver

    driver = offline_driver()
    close = AsyncMock()
    with (
        patch.object(type(driver), "_probe", AsyncMock(return_value=(17, 0))),
        patch.object(AsyncConnectionPool, "open", AsyncMock(side_effect=exc)),
        patch.object(AsyncConnectionPool, "close", close),
    ):
        error = await _error_of(driver)
    return FailedOpen(error, close.await_count, driver._pool is not None)


async def mysql_open_with_a_failing_pool(exc: BaseException) -> FailedOpen:
    """``MySQLDriver.open()`` whose probe works and whose pool cannot be created (no database)."""
    from tests.support.mysql_driver_drift import offline_my_driver

    driver = offline_my_driver()
    data = SimpleNamespace(server_version=(8, 4, 0), sql_auto_is_null=False)
    with (
        patch.object(type(driver), "_probe", AsyncMock(return_value=data)),
        patch("asyncmy.create_pool", AsyncMock(side_effect=exc)),
    ):
        error = await _error_of(driver)
    return FailedOpen(error, 0, driver._pool is not None)


def mysql_format_error(exc: BaseException) -> BaseException:
    """What formatting a statement raises when asyncmy's ``mogrify`` raises ``exc``."""
    from asyncopation.drivers.mysql.connection import _format_prepared

    try:
        _format_prepared(Mock(mogrify=Mock(side_effect=exc)), "SELECT %s", (1,))
    except Exception as raised:
        return raised
    raise AssertionError("unreachable")

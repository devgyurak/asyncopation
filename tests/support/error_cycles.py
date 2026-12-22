"""Whether a driver's error translation keeps the frames of the error it raises alive (no database:
see ``tests/support/error_lifetime.py`` for the live scenarios)."""

from __future__ import annotations

import gc
import weakref
from collections.abc import Callable
from functools import partial
from types import SimpleNamespace
from typing import Any, NoReturn

import asyncmy.errors
import psycopg

from asyncopation.drivers.errors import raise_mapped
from asyncopation.drivers.mysql.driver import _raise_acquire_error
from asyncopation.drivers.mysql.errors import raise_translated


class _Marker:
    __slots__ = ("__weakref__",)


# Partials, not functions of this module: a wrapper's frame would keep the error itself.
_psycopg: Any = partial(raise_mapped, dbapi=psycopg)
_asyncmy_acquire: Any = partial(_raise_acquire_error, alias="default")


def _kept_by_the_library() -> BaseException:
    """psycopg's ``connect()``: a local of its own frame keeps the error."""

    def connect() -> None:
        last_ex = psycopg.OperationalError("down")
        raise last_ex

    try:
        connect()
    except psycopg.Error as exc:
        return exc
    raise AssertionError("unreachable")


def _replaced_by_the_library() -> BaseException:
    """psycopg_pool's ``getconn()``: the kept error is the context of the one that is raised."""
    try:
        try:
            raise _kept_by_the_library()
        except psycopg.Error:
            raise psycopg.OperationalError("timed out") from None
    except psycopg.Error as exc:
        return exc


TRANSLATIONS: dict[str, tuple[Callable[[BaseException], NoReturn], Callable[[], BaseException]]] = {
    "psycopg": (_psycopg, lambda: psycopg.errors.UniqueViolation("dup")),
    "psycopg-kept-by-the-library": (
        partial(raise_mapped, dbapi=psycopg, move_traceback=True),
        _kept_by_the_library,
    ),
    "psycopg-replaced-by-the-library": (
        partial(raise_mapped, dbapi=psycopg, move_traceback=True),
        _replaced_by_the_library,
    ),
    "psycopg-foreign": (_psycopg, lambda: ValueError("x")),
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


def _raise_translated_in_a_frame(name: str, refs: list[weakref.ref[_Marker]]) -> None:
    """The shape of every driver call: the library raises, the ``except`` clause translates."""
    translate, build = TRANSLATIONS[name]
    marker = _Marker()
    refs.append(weakref.ref(marker))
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

"""Driver exception translation with ``DatabaseErrorWrapper`` semantics (ADR-0003 Decision 4).

Vendor-neutral: a driver passes in the exception classes of its DB-API module. No driver library
is imported here.
"""

from __future__ import annotations

import functools
from types import ModuleType
from typing import NoReturn

from django.db import (
    DatabaseError,
    DataError,
    Error,
    IntegrityError,
    InterfaceError,
    InternalError,
    NotSupportedError,
    OperationalError,
    ProgrammingError,
)

# Ported from django/db/utils.py::DatabaseErrorWrapper.__exit__ @ 6.1.3
# Changes: the wrapper/`errors_occurred` bookkeeping is dropped; the walk is a plain function over
# the driver's DB-API module so it also works for exceptions raised outside a `with` block.
# The order matters: the first Django class whose driver counterpart matches wins.
_DJANGO_ERRORS: tuple[type[Error], ...] = (
    DataError,
    OperationalError,
    IntegrityError,
    InternalError,
    ProgrammingError,
    NotSupportedError,
    DatabaseError,
    InterfaceError,
    Error,
)


@functools.cache
def django_error_pairs(dbapi: ModuleType) -> tuple[tuple[type[Error], type[BaseException]], ...]:
    """``(django class, driver class)`` pairs in Django's order, computed once per DB-API module."""
    return tuple(
        (dj_exc_type, db_exc_type)
        for dj_exc_type in _DJANGO_ERRORS
        if (db_exc_type := getattr(dbapi, dj_exc_type.__name__, None)) is not None
    )


def map_exception(exc: BaseException, dbapi: ModuleType) -> Error | None:
    """The ``django.db`` exception for a driver exception, or ``None`` if it is not one."""
    for dj_exc_type, db_exc_type in django_error_pairs(dbapi):
        if isinstance(exc, db_exc_type):
            return dj_exc_type(*exc.args)
    return None


def raise_as(
    exc: BaseException, mapped: BaseException | None, *, move_traceback: bool = False
) -> NoReturn:
    """Raise ``mapped`` from ``exc`` with its traceback, or ``exc`` itself without one.

    This frame is in the traceback of what it raises: a local that still referred to the error
    would close a reference cycle, and every frame of the traceback - with the caller's rows and
    parameters - would live until the cyclic GC runs. So it drops its references on the way out,
    as every frame that raises an error it was given must (ADR-0003 Decision 4). That is also why
    the drivers call functions here: ``contextlib`` keeps the error in its ``__exit__`` frame.

    ``move_traceback``: for a library whose own frames keep the error. ``mapped`` still shows
    every frame, and ``exc``, its cause, no longer refers to them; neither does the error ``exc``
    replaced with ``from None``, which no report shows.
    """
    try:
        if mapped is None:
            raise exc
        mapped.__traceback__ = exc.__traceback__
        if move_traceback:
            exc.__traceback__ = None
            if exc.__suppress_context__ and exc.__context__ is not None:
                exc.__context__.__traceback__ = None
        raise mapped from exc
    finally:
        del exc, mapped


def raise_mapped(
    exc: BaseException, dbapi: ModuleType, *, move_traceback: bool = False
) -> NoReturn:
    """Re-raise ``exc`` as its Django class (``__cause__`` = the driver exception)."""
    try:
        raise_as(exc, map_exception(exc, dbapi), move_traceback=move_traceback)
    finally:
        del exc

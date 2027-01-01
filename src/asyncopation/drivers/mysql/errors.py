"""asyncmy exception translation and disconnect detection (ADR-0003 Decision 4), and the server
errors that keep the connection after a quiet stream close (Decision 5 (d))."""

from __future__ import annotations

from typing import Any, NoReturn

import asyncmy.errors
from django.core.exceptions import ImproperlyConfigured
from django.db import Error as DjangoError
from django.db import IntegrityError, OperationalError, ProgrammingError

from asyncopation._django.mysql import CODES_FOR_INTEGRITYERROR
from asyncopation.drivers import passwords
from asyncopation.drivers.errors import clear_library_frames, map_exception, raise_as

# 1053 server shutdown, 2006 server has gone away, 2013 lost connection during query, 2055 lost
# connection (with the address), 1927 connection killed (MariaDB), 3169 session terminated by a
# privileged user (MySQL), 2014 commands out of sync (the protocol state is unknown, so the
# connection cannot be reused).
_DISCONNECT_CODES = frozenset({1053, 1927, 2006, 2013, 2014, 2055, 3169})

# Server errors that end the statement and leave the transaction as it was: MySQL's
# `max_execution_time` (3024), MariaDB's `max_statement_time` (1969) and KILL QUERY (1317). Only
# these keep the connection after a quiet stream close (ADR-0003 Decision 5 (d)). A lock wait
# timeout (1205) leaves the transaction on only when `innodb_rollback_on_timeout` is off (the
# default), so the code cannot tell; not listed (maintainer decision of 2026-12-05): the close
# loses the transaction.
_STATEMENT_ONLY_ERRORS = frozenset({3024, 1969, 1317})


# mysqlclient classifies server errors by errno in `_mysql.c` (`_mysql_Exception`); asyncmy has its
# own table and the two disagree for these codes (found by raising each errno from a stored
# procedure through both drivers, mysqlclient 2.3.2; a differential test repeats it). The sync
# classes win, because users catch them.
_ERRNO_CLASSES: dict[int, type[DjangoError]] = {
    1166: OperationalError,  # ER_WRONG_COLUMN_NAME (asyncmy: ProgrammingError)
    1169: IntegrityError,  # ER_DUP_UNIQUE (asyncmy: OperationalError)
    1263: OperationalError,  # WARN_DATA_TRUNCATED as an error (asyncmy: DataError)
    1364: IntegrityError,  # ER_NO_DEFAULT_FOR_FIELD (asyncmy: OperationalError)
    1366: OperationalError,  # ER_TRUNCATED_WRONG_VALUE_FOR_FIELD (asyncmy: DataError)
    1367: OperationalError,  # ER_ILLEGAL_VALUE_FOR_TYPE (asyncmy: DataError)
    2014: ProgrammingError,  # CR_COMMANDS_OUT_OF_SYNC (asyncmy: OperationalError)
}


class _DrainAbandoned(OperationalError):
    """A stream close discarded the connection inside a transaction, so the transaction is lost; a
    disconnect for ``is_disconnect``. Raised inside a transaction, also one opened with SQL, when
    the driver gave up a drain past the bound while its task was being cancelled (ADR-0003
    Decision 5 (c)); and inside a ``begin()`` transaction, whatever the cursor, when a close after
    a body error failed without a server error (the connection was lost or its protocol state is
    unknown) or the server ended it with an error other than the statement time limit or KILL QUERY
    (``_STATEMENT_ONLY_ERRORS``; Decision 5 (d))."""


def raise_login_timeout(exc: BaseException, limit: float, alias: str) -> NoReturn:
    """Raise the timeout of one MySQL/MariaDB login in ``open()`` (probe or ``min_size`` fill).

    Clears the library frames of the timeout and of the cancellation behind it (``auth.py`` holds
    the password), drops its references, and maps to Django's ``OperationalError(2013, ...)``
    with asyncmy's lost-connection error as its cause (a disconnect for ``is_disconnect``).
    """
    try:
        clear_library_frames(exc, "asyncmy")
        shown = f"{limit:g}"
        seconds = f"{shown} second" if shown == "1" else f"{shown} seconds"
        raw = asyncmy.errors.OperationalError(
            2013,
            f"Lost connection to MySQL server during login for {alias!r} "
            f"(connect_timeout of {seconds} expired)",
        )
        try:
            raise_translated(raw)
        finally:
            del raw
    finally:
        del exc


def django_error(exc: BaseException) -> Exception | None:
    """The exception to raise for one of asyncmy's, or ``None`` if it passes unchanged.

    Ported from django/db/backends/mysql/base.py::CursorWrapper.execute @ 6.1.3: an
    ``OperationalError`` carrying one of ``codes_for_integrityerror`` becomes ``IntegrityError``;
    the ordinary MRO mapping applies to everything else. asyncmy's ``RuntimeError`` for a missing
    ``cryptography`` package (needed by ``caching_sha2_password``) becomes ``ImproperlyConfigured``.
    """
    # Ported from django/db/backends/mysql/base.py::CursorWrapper.execute @ 6.1.3
    # Changes: awaited driver, applied around every statement type; the remap is a pure function.
    if isinstance(exc, asyncmy.errors.Error):
        code = exc.args[0] if exc.args else None
        if code in _ERRNO_CLASSES:
            return _ERRNO_CLASSES[code](*exc.args)
        if isinstance(exc, asyncmy.errors.OperationalError) and code in CODES_FOR_INTEGRITYERROR:
            return IntegrityError(*exc.args)
        return map_exception(exc, asyncmy.errors)
    if isinstance(exc, RuntimeError) and "cryptography" in str(exc):
        return ImproperlyConfigured(
            f"{exc} Install it with `pip install cryptography` "
            "(or `pip install django-asyncopation[mysql]`)."
        )
    return None


def raise_translated(exc: BaseException) -> NoReturn:
    """Re-raise ``exc`` as ``django_error`` says (``__cause__`` = the driver exception)."""
    try:
        raise_as(exc, django_error(exc))
    finally:
        del exc  # no reference cycle through its traceback (see `raise_as`)


def is_disconnect(exc: BaseException) -> bool:
    """True when ``exc`` (raw asyncmy, or its mapped Django form) means the connection is gone.

    The pool-timeout ``OperationalError`` is raised by the driver itself and has no asyncmy cause.
    """
    if passwords.is_password_error(exc):
        return False
    if isinstance(exc, _DrainAbandoned):
        return True
    raw = exc if isinstance(exc, asyncmy.errors.Error) else exc.__cause__
    if not isinstance(raw, asyncmy.errors.Error):
        return False
    if isinstance(raw, asyncmy.errors.InterfaceError):
        return (
            True  # closed / cancelled connection ("Cancelled during execution", "Already closed")
        )
    return isinstance(raw, asyncmy.errors.OperationalError) and (
        bool(raw.args) and raw.args[0] in _DISCONNECT_CODES
    )


def keeps_connection(raw: Any, exc: Exception) -> bool:
    """Only an error the server reported leaves the protocol in a known state: anything else (a
    decoder's ``ValueError`` while a result set is being read, a malformed packet, a lost
    connection) may leave unread packets behind, and the next borrower would fail with an
    unrelated error."""
    return (
        raw.connected
        and isinstance(exc, asyncmy.errors.Error)
        and not isinstance(exc, asyncmy.errors.InternalError)
        and not is_disconnect(exc)
    )

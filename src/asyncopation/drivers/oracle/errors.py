"""python-oracledb exception translation and disconnect detection (ADR-0003 Decision 4, ADR-0024 Decision 4)."""

from __future__ import annotations

from typing import Any, NoReturn

import oracledb
from django.db import IntegrityError

from asyncopation.drivers import passwords
from asyncopation.drivers.errors import map_exception, raise_as

_ROLLED_BACK = (
    2091  # ORA-02091: the server rolled the transaction back, and names the reason in the text
)
# DPY-4011: the server or the network closed the connection; python-oracledb gives this code to some thirty errors of the
# server. DPY-4033 and DPY-3008: it said so between two statements (idle for too long, and others). DPY-1001: the connection
# was closed on this side, also by `terminate()`.
_DISCONNECT_CODES = frozenset({"DPY-4011", "DPY-4033", "DPY-3008", "DPY-1001"})


def _details(exc: BaseException) -> Any:
    """python-oracledb's error object, or None."""
    return exc.args[0] if isinstance(exc, oracledb.Error) and exc.args else None


# Ported from django/db/backends/oracle/base.py::wrap_oracle_errors @ 6.1.4
# Changes: a function of the error, applied around every call.
def django_error(exc: BaseException) -> Exception | None:
    """The exception to raise for one of python-oracledb's, or ``None`` if it passes unchanged."""
    details = _details(exc)
    if (
        isinstance(exc, oracledb.DatabaseError)
        and getattr(details, "code", None) == _ROLLED_BACK
        and ("ORA-02291" in details.message or "ORA-00001" in details.message)
    ):
        return IntegrityError(*exc.args)
    return map_exception(exc, oracledb)


def raise_translated(exc: BaseException) -> NoReturn:
    """Re-raise ``exc`` as ``django_error`` says (``__cause__`` = the driver exception)."""
    try:
        raise_as(exc, django_error(exc))
    finally:
        del exc  # no reference cycle through its traceback (see `raise_as`)


def is_disconnect(exc: BaseException) -> bool:
    """True when ``exc`` (raw python-oracledb, or its mapped Django form) means the connection is gone."""
    if passwords.is_password_error(exc):
        return False
    raw = exc if isinstance(exc, oracledb.Error) else exc.__cause__
    details = None if raw is None else _details(raw)
    return getattr(details, "full_code", None) in _DISCONNECT_CODES


def ended_the_transaction(exc: BaseException) -> bool:
    """Whether the server rolled the transaction back when it refused to commit it."""
    return getattr(_details(exc), "code", None) == _ROLLED_BACK

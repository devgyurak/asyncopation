"""Django's own connection inside an open block (ADR-0016).

``obj.asave()``, ``objects.acreate()``, ``book.tags.aadd()``, a synchronous signal receiver: they run on Django's
connection, so a block neither contains nor rolls back what they write. ``install()`` puts a check in front of every
statement of Django's connections. Inside an open block of the same database a write or a row lock
raises ``TransactionEscapeError`` before it is sent, and a read warns.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import warnings
from collections.abc import Callable, Generator
from typing import Any

from asyncopation._django import guard as dg
from asyncopation.connection.executor import block_open
from asyncopation.connection.statements import statement_kind, table_read
from asyncopation.errors import TransactionEscapeError, TransactionEscapeWarning

__all__ = ["allow_django_connection", "install"]


class _Permit:
    """One use of ``allow_django_connection()``."""

    __slots__ = ("valid",)

    def __init__(self) -> None:
        self.valid = True


_permits: contextvars.ContextVar[frozenset[_Permit]] = contextvars.ContextVar(
    "asyncopation_django_connection_permits", default=frozenset()
)
"""Each use adds and removes only its own entry of the value it finds: the async receivers of one signal share a
Context, and Django writes copies of it back. An entry that such a write-back brings back is no longer valid."""

_OUR_FILES = os.path.join(os.path.dirname(os.path.dirname(__file__)), "")
_WHERE = (
    "inside an open transaction of asyncopation (an async_atomic block, or a method that opens one:"
    " adelete(), aget_or_create(), aupdate_or_create())"
)
_ADVICE = (
    "Use asave(obj), adelete(obj), aobjects or aq(...) instead. If it is meant to run outside the"
    " transaction, wrap the call, or the one that sends the signal, in"
    " asyncopation.allow_django_connection()"
)


@contextlib.contextmanager
def allow_django_connection() -> Generator[None]:
    """Let Django's own connection be used inside an open ``async_atomic`` block, for what must not be part of the
    transaction (an audit row that survives a rollback, ``alogin()``)::

        with allow_django_connection():
            await AuditEntry.objects.acreate(...)  # committed at once, whatever becomes of the block

    It changes nothing about where a statement runs: ``asave(obj)`` and the other methods of Asyncopation stay in the
    block. It holds for the code it encloses and the threads and tasks started there, until it ends."""
    permit = _Permit()
    _permits.set(_permits.get() | {permit})
    try:
        yield
    finally:
        permit.valid = False
        _permits.set(_permits.get() - {permit})


def install() -> None:
    """Check the statements of the connections Django opens from now on; again is a no-op."""
    dg.wrap_statements(_checked)


def _checked(
    execute: Callable[..., Any], sql: Any, params: Any, many: bool, context: dict[str, Any]
) -> Any:
    alias = context["connection"].alias
    if block_open(alias) and not any(permit.valid for permit in _permits.get()):
        _check(sql, alias)
    return execute(sql, params, many, context)


def _check(sql: Any, alias: str) -> None:
    kind = statement_kind(sql)
    if kind == "write":
        raise TransactionEscapeError(
            f"Django's own connection to {alias!r} was about to write or lock rows {_WHERE}. That would not"
            f" be part of the transaction and would stay when it rolls back. {_ADVICE}"
        )
    if kind == "read" and (table := table_read(sql)):
        warnings.warn(
            f"Django's own connection to {alias!r} read {table} {_WHERE}. It does not see what the"
            f" transaction wrote. {_ADVICE}",
            TransactionEscapeWarning,
            skip_file_prefixes=(dg.DJANGO_FILES, _OUR_FILES),
        )

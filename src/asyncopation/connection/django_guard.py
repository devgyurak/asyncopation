"""Django's own connection inside an open block (ADR-0016).

``obj.asave()``, ``objects.acreate()``, ``book.tags.aadd()``, a synchronous signal receiver: they run on Django's
connection, so a block neither contains nor rolls back what they write. ``install()`` puts a check in front of every
statement of Django's connections. Inside an open block of the same database a write or a row lock
raises ``TransactionEscapeError`` before it is sent, and a read warns. A test that rolls back counts as a block
(ADR-0025 Decision 8), for the whole process: a fixture and its test do not share a Context.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import warnings
from collections import Counter
from collections.abc import Callable, Generator, Iterable
from typing import Any, NoReturn

from asyncopation._django import guard as dg
from asyncopation.connection import registry
from asyncopation.connection.executor import block_open
from asyncopation.connection.statements import statement_kind, table_read
from asyncopation.errors import TransactionEscapeError, TransactionEscapeWarning

__all__ = [
    "allow_django_connection",
    "as_if_in_a_block",
    "install",
    "refuse_session_use",
]


class _Permit:
    """One use of ``allow_django_connection()``."""

    __slots__ = ("used", "valid")

    def __init__(self) -> None:
        self.used = self.valid = False

    def __enter__(self) -> None:
        if self.used:
            raise RuntimeError("call allow_django_connection() again for each `with` block")
        self.used = self.valid = True
        _permits.set(_permits.get() | {self})

    def __exit__(self, *exc_info: object) -> None:
        self.valid = False
        _permits.set(_permits.get() - {self})

    def __call__(self, *args: object) -> NoReturn:
        # Around an `async def` it would end before the coroutine runs.
        raise TypeError(
            "allow_django_connection() is a context manager, not a decorator: use"
            " `with allow_django_connection():` inside the function"
        )


_permits: contextvars.ContextVar[frozenset[_Permit]] = contextvars.ContextVar(
    "asyncopation_django_connection_permits", default=frozenset()
)
"""Each use adds and removes only its own entry of the value it finds: the async receivers of one signal share a
Context, and Django writes copies of it back. An entry that such a write-back brings back is no longer valid."""

_POSTGRESQL = "django.db.backends.postgresql"
_OUR_FILES = os.path.join(os.path.dirname(os.path.dirname(__file__)), "")
_WHERE = (
    "inside an open transaction of asyncopation (an async_atomic block, a method that opens one:"
    " adelete(), aget_or_create(), aupdate_or_create(), or a test with rolled_back() or RollbackTestCase)"
)
_ADVICE = (
    "Use asave(obj), adelete(obj), aobjects or aq(...) instead. If it is meant to run outside the"
    " transaction, wrap the call, or the one that sends the signal, in"
    " asyncopation.allow_django_connection()"
)


def allow_django_connection() -> contextlib.AbstractContextManager[None]:
    """Let Django's own connection be used inside an open ``async_atomic`` block, for what must not be part of the
    transaction (an audit row that survives a rollback)::

        with allow_django_connection():
            await AuditEntry.objects.acreate(...)  # committed at once, whatever becomes of the block

    It changes nothing about where a statement runs: ``asave(obj)`` and the other methods of Asyncopation stay in the
    block. It holds for the code it encloses, the tasks created there and the threads that carry their context
    (``sync_to_async``, ``asyncio.to_thread``), until it ends."""
    return _Permit()


_test_classes: Counter[str] = Counter()  # alias -> how many RollbackTestCases are being run
# ``registry.reset()`` leaves it alone: it belongs to the classes that the runner has under way.


@contextlib.contextmanager
def as_if_in_a_block(aliases: Iterable[str]) -> Generator[None]:
    """Check Django's connections to ``aliases`` as inside a block, in every thread: what ``setUpTestData()`` writes
    would not be seen by the tests of a ``RollbackTestCase``."""
    counted = Counter(aliases)
    _test_classes.update(counted)
    try:
        yield
    finally:
        _test_classes.subtract(counted)


def _in_a_transaction(alias: str) -> bool:
    return (
        block_open(alias)
        or _test_classes[alias] > 0
        or (bool(registry.rolled_back) and registry.is_rolled_back(alias))
    )


def install() -> None:
    """Check the statements of the connections Django opens from now on; again is a no-op."""
    dg.wrap_statements(_checked)


def _is_permitted() -> bool:
    return any(permit.valid for permit in _permits.get())


def refuse_session_use(manager: Any, what: str) -> None:
    """Before synchronous code loads or deletes a session of ``asyncopation.sessions.db`` through ``manager``. In a test
    that rolls back it would not find the row, and Django's store takes that for an answer: it goes on with a new
    session, or leaves the row there."""
    if not registry.rolled_back:
        return  # the router of the project is not asked
    alias = manager.db
    if registry.is_rolled_back(alias) and not _is_permitted():
        raise TransactionEscapeError(
            f"Synchronous code was about to {what} a session on Django's own connection to {alias!r}, in a test with"
            " rolled_back() or RollbackTestCase. It does not see the sessions of the test. Use the async methods of the"
            " session; what `await request.session.aget(...)` loaded before, synchronous code can read and change"
        )


def _checked(
    execute: Callable[..., Any], sql: Any, params: Any, many: bool, context: dict[str, Any]
) -> Any:
    alias = context["connection"].alias
    if _in_a_transaction(alias) and not _is_permitted():
        _check(sql, alias)
    return execute(sql, params, many, context)


def _knows_dual(alias: str) -> bool:
    """From our own configuration: of Django's connection we read the alias only (ADR-0016 Decision 1)."""
    config = registry.configs().get(alias)
    return config is None or config.engine_name != _POSTGRESQL


def _check(sql: Any, alias: str) -> None:
    kind = statement_kind(sql)
    if kind == "write":
        raise TransactionEscapeError(
            f"Django's own connection to {alias!r} was about to write or lock rows {_WHERE}. That would not"
            f" be part of the transaction and would stay when it rolls back. {_ADVICE}"
        )
    if kind == "read" and (table := table_read(sql, knows_dual=_knows_dual(alias))):
        warnings.warn(
            f"Django's own connection to {alias!r} read {table} {_WHERE}. It does not see what the"
            f" transaction wrote. {_ADVICE}",
            TransactionEscapeWarning,
            skip_file_prefixes=(dg.DJANGO_FILES, _OUR_FILES),
        )

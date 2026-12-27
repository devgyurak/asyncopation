"""The ADR-0005 integration Validation item (#9): `assert_num_queries` counts what Django's
`assertNumQueries` counts for an atomic block with savepoints.

The async side runs the same script in one of two forms: `async_atomic` blocks nested as Django's
`atomic()` blocks are (the Validation item itself), or the calls those blocks make on a pinned
executor (`"executor"`: `begin()` for the outermost block, `savepoint()` / `release_savepoint()`
for a nested one, `rollback_to_savepoint()` then `release_savepoint()` for a nested one that
raised, and `commit()` / `rollback()` at the end), which keeps the executor's own control calls
covered.

The sync side runs in a worker thread in autocommit (no test-wide transaction), as an outermost
`atomic()` in production: it begins a transaction rather than a savepoint.
"""

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from django.db import connections, transaction

from asyncopation import aq
from asyncopation.connection.executor import pin
from asyncopation.testing import QueryCapture, assert_num_queries, capture_queries
from asyncopation.transaction import async_atomic
from harness.catalog.models import Book
from harness.settings import VENDOR
from tests.support.capture.counts import fresh_capture
from tests.support.seeded import in_sync

ALIAS = "default"

type Form = Literal["async_atomic", "executor"]
SCRIPT_FORMS: tuple[Form, ...] = ("async_atomic", "executor")


class Undo(Exception):
    """Raised to leave an atomic block with an exception (its changes are rolled back)."""


@dataclass(frozen=True)
class Parity:
    sync_count: int
    async_count: int
    sync_shapes: list[str]
    async_shapes: list[str]


def shape(sql: str) -> str:
    """The statement type: `SELECT`, `BEGIN`, `SAVEPOINT`, `RELEASE SAVEPOINT`, ... (Django's and
    asyncopation's text differ: quoted savepoint ids, the descriptive text of ADR-0005)."""
    words = sql.upper().removeprefix("-- ").split()  # Django only logs a release on Oracle
    if words[:2] == ["ROLLBACK", "TO"]:
        return "ROLLBACK TO SAVEPOINT"
    if words[0] == "RELEASE":
        return "RELEASE SAVEPOINT"
    return words[0]


def _sync_script(*, rolled_back: bool) -> None:
    with transaction.atomic(using=ALIAS):
        Book.objects.count()
        with transaction.atomic(using=ALIAS):
            Book.objects.count()
        try:
            with transaction.atomic(using=ALIAS):
                Book.objects.count()
                raise Undo
        except Undo:
            pass
        if rolled_back:
            raise Undo


async def _atomic_script(*, rolled_back: bool) -> None:
    """`_sync_script` with `async_atomic`."""
    async with async_atomic(using=ALIAS):
        await aq(Book.objects.all()).acount()
        async with async_atomic(using=ALIAS):
            await aq(Book.objects.all()).acount()
        try:
            async with async_atomic(using=ALIAS):
                await aq(Book.objects.all()).acount()
                raise Undo
        except Undo:
            pass
        if rolled_back:
            raise Undo


async def _executor_script(*, rolled_back: bool) -> None:
    """`_sync_script` as the calls its `atomic()` blocks make, on a pinned executor."""
    async with pin(ALIAS) as executor:
        await executor.begin()
        await aq(Book.objects.all()).acount()
        await executor.savepoint("s1")
        await aq(Book.objects.all()).acount()
        await executor.release_savepoint("s1")
        await executor.savepoint("s2")
        await aq(Book.objects.all()).acount()
        await executor.rollback_to_savepoint("s2")
        await executor.release_savepoint("s2")
        if rolled_back:
            await executor.rollback()
        else:
            await executor.commit()


_SCRIPTS: dict[Form, Callable[..., Awaitable[None]]] = {
    "async_atomic": _atomic_script,
    "executor": _executor_script,
}


async def _async_script(form: Form, *, rolled_back: bool) -> None:
    with contextlib.suppress(Undo):
        await _SCRIPTS[form](rolled_back=rolled_back)


async def django_capture(*, rolled_back: bool) -> list[str]:
    """The SQL Django's `CaptureQueriesContext` (what `assertNumQueries` counts) captures."""

    def run() -> list[str]:
        with fresh_capture(ALIAS) as captured, contextlib.suppress(Undo):
            _sync_script(rolled_back=rolled_back)
        return [query["sql"] for query in captured]

    return await in_sync(run)


async def parity(form: Form, *, rolled_back: bool) -> Parity:
    sync_sqls = await django_capture(rolled_back=rolled_back)
    with capture_queries(ALIAS) as captured:
        await _async_script(form, rolled_back=rolled_back)
    async_sqls = [query.sql for query in captured]
    return Parity(
        len(sync_sqls),
        len(async_sqls),
        [shape(sql) for sql in sync_sqls],
        [shape(sql) for sql in async_sqls],
    )


async def asserted_with_django_count(form: Form, *, rolled_back: bool) -> AssertionError | None:
    """`assert_num_queries(<Django's count>)` around the async script: what it raised, if
    anything."""
    expected = len(await django_capture(rolled_back=rolled_back))
    try:
        async with assert_num_queries(expected, using=ALIAS):
            await _async_script(form, rolled_back=rolled_back)
    except AssertionError as exc:  # all `assert_num_queries` raises at a clean exit
        return exc
    return None


class Marked(Exception):
    """Raised in a nested block without a savepoint: the outer transaction needs a rollback."""


type RefusedCall = Literal[
    "read", "stream", "savepoint", "release_savepoint", "rollback_to_savepoint"
]
# The calls the rollback gate refuses: a statement (a read through the public API), a stream and
# the three savepoint calls. asyncopation has no public streaming read or savepoint call that
# reaches the gate (a nested `async_atomic` in a marked transaction makes no savepoint, as Django's
# `atomic()`), so those are made on the pinned executor of the block; Django's side makes the same
# calls on its connection (`iterator()`, `connection.savepoint()` / `savepoint_commit()` /
# `savepoint_rollback()`). A RELEASE or ROLLBACK TO goes to a savepoint made before the transaction
# was marked, on each side.
REFUSED_CALLS: tuple[RefusedCall, ...] = (
    "read",
    "stream",
    "savepoint",
    "release_savepoint",
    "rollback_to_savepoint",
)
# Oracle has no RELEASE: Django writes it into its log and refuses nothing. Ours is refused on every backend.
REFUSED_BY_DJANGO: dict[RefusedCall, str | None] = {
    call: None
    if (VENDOR, call) == ("oracle", "release_savepoint")
    else "TransactionManagementError"
    for call in REFUSED_CALLS
}
_TO_A_SAVEPOINT = ("release_savepoint", "rollback_to_savepoint")


@dataclass(frozen=True)
class Refused:
    """A call refused in a transaction marked for rollback, on each side."""

    sync_count: int  # Django's log text of the refused statement is not the SQL: count only
    async_shapes: list[str]
    sync_error: str | None
    async_error: str | None


def _sync_call(call: RefusedCall, sid: str) -> None:
    connection = connections[ALIAS]
    if call == "read":
        Book.objects.count()
    elif call == "stream":
        list(Book.objects.iterator(chunk_size=10))
    elif call == "savepoint":
        connection.savepoint()
    elif call == "release_savepoint":
        connection.savepoint_commit(sid)
    else:
        connection.savepoint_rollback(sid)


async def _async_call(call: RefusedCall) -> None:
    if call == "read":
        await aq(Book.objects.all()).acount()
        return
    async with pin(ALIAS) as executor:  # the block's own executor (the owner re-pins it)
        if call == "stream":
            async with executor.stream("SELECT 1", None, 10):
                pass
        elif call == "savepoint":
            await executor.savepoint("s1")
        else:
            await getattr(executor, call)("s1")


def _refused_sync(call: RefusedCall) -> str | None:
    with transaction.atomic(using=ALIAS):
        sid = connections[ALIAS].savepoint() if call in _TO_A_SAVEPOINT else ""
        with contextlib.suppress(Marked), transaction.atomic(using=ALIAS, savepoint=False):
            raise Marked
        try:
            _sync_call(call, sid)
        except transaction.TransactionManagementError as exc:
            return type(exc).__name__
    return None


async def _refused_async(call: RefusedCall) -> str | None:
    error: str | None = None
    with contextlib.suppress(transaction.TransactionManagementError):  # D3: the exit raises too
        async with async_atomic(using=ALIAS):
            if call in _TO_A_SAVEPOINT:
                async with pin(ALIAS) as executor:
                    await executor.savepoint("s1")
            with contextlib.suppress(Marked):
                async with async_atomic(using=ALIAS, savepoint=False):
                    raise Marked
            try:
                await _async_call(call)
            except transaction.TransactionManagementError as exc:
                error = type(exc).__name__
    return error


async def refused_in_a_marked_transaction(call: RefusedCall = "read") -> Refused:
    """Django logs a call its rollback gate refuses (`debug_sql` writes the log entry in a
    `finally`), so `assertNumQueries` counts it; `async_atomic` refuses it before the executors'
    `_run` (ADR-0011 Decision 8), so no event is sent and `capture_queries` does not."""

    def run() -> tuple[list[str], str | None]:
        with fresh_capture(ALIAS) as captured:
            error = _refused_sync(call)
        return [query["sql"] for query in captured], error

    sync_sqls, sync_error = await in_sync(run)
    with capture_queries(ALIAS) as captured:
        async_error = await _refused_async(call)
    return Refused(
        len(sync_sqls), [shape(query.sql) for query in captured], sync_error, async_error
    )


@dataclass(frozen=True)
class OuterCounts:
    """The count of one atomic block on each side when Django's runs in an outer transaction."""

    sync_count: int
    async_count: int


def _sync_in_an_outer_transaction(*, rolled_back: bool) -> int:
    """One `atomic()` block around one read, inside the outer transaction Django's `TestCase`
    wraps each test in (its own outer `atomic()`, rolled back afterwards): the block is a
    savepoint."""
    with transaction.atomic(using=ALIAS):
        # the inner `atomic()` is the block whose queries count
        with (
            fresh_capture(ALIAS) as captured,
            contextlib.suppress(Undo),
            transaction.atomic(using=ALIAS),
        ):
            Book.objects.count()
            if rolled_back:
                raise Undo
        transaction.set_rollback(True, using=ALIAS)
    return len(captured)


async def in_an_outer_transaction(*, rolled_back: bool) -> OuterCounts:
    """Django's block inside an outer transaction against the same `async_atomic` block, which runs
    its own transaction on its own connection."""
    sync_count = await in_sync(lambda: _sync_in_an_outer_transaction(rolled_back=rolled_back))
    with capture_queries(ALIAS) as captured, contextlib.suppress(Undo):
        async with async_atomic(using=ALIAS):
            await aq(Book.objects.all()).acount()
            if rolled_back:
                raise Undo
    return OuterCounts(sync_count, len(captured))


@dataclass(frozen=True)
class SyncOrmCaptured:
    capture: QueryCapture
    count: int


async def sync_orm_captured() -> SyncOrmCaptured:
    """`Book.objects.count()` run through `sync_to_async` (as Django core async does) inside a
    capture: the capture's scope is asyncopation's queries only."""
    with capture_queries(ALIAS) as captured:
        count = await in_sync(Book.objects.count)
    return SyncOrmCaptured(captured, count)

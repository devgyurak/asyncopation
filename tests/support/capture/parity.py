"""The ADR-0005 integration Validation item (#9): `assert_num_queries` counts what Django's
`assertNumQueries` counts for an atomic block with savepoints.

Until `async_atomic` (#19) the async side is a stand-in that makes the calls Django's nested
`atomic()` blocks make, on a pinned connection: `begin()` for the outermost block, `savepoint()` /
`release_savepoint()` for a nested one, `rollback_to_savepoint()` then `release_savepoint()` for a
nested one that raised, and `commit()` / `rollback()` at the end. #19 re-runs the item with
`async_atomic`.

The sync side runs in a worker thread in autocommit (no test-wide transaction), as an outermost
`atomic()` in production: it begins a transaction rather than a savepoint.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import Any

from django.db import transaction

from asyncopation import aq
from asyncopation.connection.executor import pin
from asyncopation.testing import QueryCapture, assert_num_queries, capture_queries
from harness.catalog.models import Book
from tests.support.capture.counts import fresh_capture
from tests.support.seeded import in_sync

ALIAS = "default"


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
    words = sql.upper().split()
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


async def _async_script(executor: Any, *, rolled_back: bool) -> None:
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


async def django_capture(*, rolled_back: bool) -> list[str]:
    """The SQL Django's `CaptureQueriesContext` (what `assertNumQueries` counts) captures."""

    def run() -> list[str]:
        with fresh_capture(ALIAS) as captured, contextlib.suppress(Undo):
            _sync_script(rolled_back=rolled_back)
        return [query["sql"] for query in captured]

    return await in_sync(run)


async def parity(*, rolled_back: bool) -> Parity:
    sync_sqls = await django_capture(rolled_back=rolled_back)
    async with pin(ALIAS) as executor:
        with capture_queries(ALIAS) as captured:
            await _async_script(executor, rolled_back=rolled_back)
    async_sqls = [query.sql for query in captured]
    return Parity(
        len(sync_sqls),
        len(async_sqls),
        [shape(sql) for sql in sync_sqls],
        [shape(sql) for sql in async_sqls],
    )


async def asserted_with_django_count(*, rolled_back: bool) -> BaseException | None:
    """`assert_num_queries(<Django's count>)` around the async script: what it raised, if
    anything."""
    expected = len(await django_capture(rolled_back=rolled_back))
    try:
        async with pin(ALIAS) as executor, assert_num_queries(expected, using=ALIAS):
            await _async_script(executor, rolled_back=rolled_back)
    except BaseException as exc:
        return exc
    return None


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

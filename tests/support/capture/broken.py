"""A transaction whose connection the server ended (#9, ADR-0005 Decision 7): what Django's
`assertNumQueries` and `capture_queries` count for the same `atomic()` / `async_atomic()` block.

The block reads its own session id (`pg_backend_pid()` / `CONNECTION_ID()`), then a second
session ends exactly that session (`pg_terminate_backend(pid)` / `KILL pid`) and waits until the
server no longer lists it. The docker servers are shared with other sessions: only the id the
block read is ever ended. Then one of the `BROKEN_CASES` follows:

- `statement-uncaught`: a statement in the block finds the connection lost, its error leaves the
  block;
- `statement-caught`: the same, the block catches the error and exits normally;
- `later-statement`: as `statement-caught`, then one more statement in the block (its error
  caught too);
- `stream-uncaught`: a stream finds the loss (Django: `iterator()`), its error leaves the block;
- `nested-release`: the session is read and ended inside a nested block, whose RELEASE SAVEPOINT
  finds the loss as the nested block exits normally;
- `after-nested`: the same, with one more statement after the nested block (Oracle, whose release sends nothing);
- `exit-commit`: no statement follows, the block exits normally (its COMMIT finds the loss);
- `exit-rollback`: no statement follows, the block raises (its ROLLBACK finds the loss).

Each side reports its count, the statement types it captured and the error that left the block.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass
from typing import Any

from django.db import Error, connections, transaction
from django.db.transaction import TransactionManagementError

from asyncopation.testing import capture_queries
from asyncopation.transaction import async_atomic
from harness.catalog.models import Book
from harness.settings import VENDOR
from tests.support.bare_select import SELECT_1
from tests.support.capture.counts import fresh_capture
from tests.support.capture.parity import shape
from tests.support.oracle_admin import end_oracle_session
from tests.support.seeded import in_sync
from tests.support.transaction.live_sql import (
    ALIAS,
    BACKEND_PID_SQL,
    ScenarioError,
    current,
    error_class,
)

BROKEN_CASES = (
    "statement-uncaught",
    "statement-caught",
    "later-statement",
    "stream-uncaught",
    "nested-release",
    "after-nested",
    "exit-commit",
    "exit-rollback",
)

_END_SESSION = {
    "postgresql": "SELECT pg_terminate_backend(%s)",
    "mysql": "KILL %s",
    "mariadb": "KILL %s",
}
_SESSION_LISTED = {
    "postgresql": "SELECT COUNT(*) FROM pg_stat_activity WHERE pid = %s",
    "mysql": "SELECT COUNT(*) FROM information_schema.processlist WHERE id = %s",
    "mariadb": "SELECT COUNT(*) FROM information_schema.processlist WHERE id = %s",
}
_ENDED_WITHIN = 10.0


async def _end_on_oracle(session: int) -> None:
    if not await end_oracle_session(session):
        raise RuntimeError(f"session {session} did not end")


def end_session(pid: int) -> None:
    """End the session `pid` from a second session of its own (a new Django connection in this
    thread; the administrator's on Oracle), and wait until the server no longer lists it."""
    if VENDOR == "oracle":
        asyncio.run(_end_on_oracle(pid))
        return
    other = connections.create_connection(ALIAS)
    try:
        with other.cursor() as cursor:
            cursor.execute(_END_SESSION[VENDOR], (pid,))
        deadline = time.monotonic() + _ENDED_WITHIN
        while True:
            with other.cursor() as cursor:
                cursor.execute(_SESSION_LISTED[VENDOR], (pid,))
                if cursor.fetchall()[0][0] == 0:
                    return
            if time.monotonic() > deadline:
                raise TimeoutError(f"session {pid} is still listed after {_ENDED_WITHIN}s")
            time.sleep(0.02)
    finally:
        other.close()


@dataclass(frozen=True)
class BrokenSide:
    count: int
    shapes: list[str]
    error: str | None
    """The class of the error that left the block (`error_class`)."""
    failed: list[str]
    """The types of the captured queries that failed (asyncopation's side; Django's log does not
    say)."""


@dataclass(frozen=True)
class Broken:
    django: BrokenSide
    ours: BrokenSide

    @property
    def counts(self) -> tuple[int, int]:
        """(Django's, asyncopation's)."""
        return self.django.count, self.ours.count


class SessionNotEnded(Exception):
    """`end_session` could not end the block's session (never caught as the block's error)."""


def _ended(pid: int) -> None:
    try:
        end_session(pid)
    except Exception as exc:
        raise SessionNotEnded(f"could not end session {pid}") from exc


def _sync_lose_the_connection(connection: Any) -> None:
    with connection.cursor() as cursor:
        cursor.execute(BACKEND_PID_SQL)
        pid = cursor.fetchall()[0][0]
    _ended(pid)


def _sync_statement(connection: Any) -> None:
    with connection.cursor() as cursor:
        cursor.execute(SELECT_1)


def _sync_block(case: str) -> None:
    connection = connections[ALIAS]
    with transaction.atomic(using=ALIAS):
        if case in ("nested-release", "after-nested"):
            with transaction.atomic(using=ALIAS):
                _sync_lose_the_connection(connection)
            if case == "after-nested":
                _sync_statement(connection)
            return
        _sync_lose_the_connection(connection)
        if case == "statement-uncaught":
            _sync_statement(connection)
        elif case == "stream-uncaught":
            list(Book.objects.iterator(chunk_size=10))
        elif case in ("statement-caught", "later-statement"):
            for _ in range(2 if case == "later-statement" else 1):
                with contextlib.suppress(Error):  # an `InterfaceError` is no `DatabaseError`
                    _sync_statement(connection)
        elif case == "exit-rollback":
            raise ScenarioError("the block fails")


def _django_side(case: str) -> BrokenSide:
    error: str | None = None
    with fresh_capture(ALIAS) as captured:
        try:
            _sync_block(case)
        except SessionNotEnded:
            raise
        except Exception as exc:
            error = error_class(exc)
    sqls = [query["sql"] for query in captured]
    return BrokenSide(len(sqls), [shape(sql) for sql in sqls], error, [])


async def _lose_the_connection() -> None:
    pid = (await current().fetch_all(BACKEND_PID_SQL, None))[0][0]
    await in_sync(lambda: _ended(pid))


async def _our_block(case: str) -> None:
    async with async_atomic(using=ALIAS):
        if case in ("nested-release", "after-nested"):
            async with async_atomic(using=ALIAS):
                await _lose_the_connection()
            if case == "after-nested":
                await current().fetch_all(SELECT_1, None)
            return
        await _lose_the_connection()
        if case == "statement-uncaught":
            await current().fetch_all(SELECT_1, None)
        elif case == "stream-uncaught":
            async with current().stream(SELECT_1, None, 10) as chunks:
                _ = [chunk async for chunk in chunks]
        elif case in ("statement-caught", "later-statement"):
            for _ in range(2 if case == "later-statement" else 1):
                with contextlib.suppress(Error, TransactionManagementError):
                    await current().fetch_all(SELECT_1, None)
        elif case == "exit-rollback":
            raise ScenarioError("the block fails")


async def _our_side(case: str) -> BrokenSide:
    error: str | None = None
    with capture_queries(ALIAS) as captured:
        try:
            await _our_block(case)
        except SessionNotEnded:
            raise
        except Exception as exc:
            error = error_class(exc)
    failed = [shape(query.sql) for query in captured if query.error is not None]
    return BrokenSide(len(captured), [shape(query.sql) for query in captured], error, failed)


async def broken_transaction(case: str) -> Broken:
    """Case `case` of `BROKEN_CASES` on Django's sync connection, then with `async_atomic`."""
    django = await in_sync(lambda: _django_side(case))
    return Broken(django, await _our_side(case))


def per_backend(table: dict[str, dict[str, Any]]) -> list[Any]:
    """`pytest.param(case, expected)` for every case of `table[vendor]`, run on that vendor only
    (id `<vendor>-<case>`)."""
    import pytest

    return [
        pytest.param(
            case,
            expected,
            id=f"{vendor}-{case}",
            marks=pytest.mark.skipif(vendor != VENDOR, reason=f"{vendor} only"),
        )
        for vendor, cases in table.items()
        for case, expected in cases.items()
    ]

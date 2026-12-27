"""What a database error keeps alive once the caller dropped it, on the live test database.

The drivers translate their library's errors to ``django.db`` classes. A frame of that translation
that still refers to the error it raises makes a reference cycle through the error's traceback, and
the cycle keeps every frame of the traceback - with the caller's rows and parameters - until the
cyclic GC runs (ADR-0003 Decision 4). ``error_lifetime`` runs one failing scenario with the cyclic
GC off and reports whether a local of the caller's frame outlived the error.
"""

from __future__ import annotations

import asyncio
import gc
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from asyncopation import aq, async_atomic
from asyncopation.connection.executor import pin
from harness.catalog.models import Author
from harness.settings import VENDOR
from tests.support.bare_select import FROM_NO_TABLE, SELECT_1
from tests.support.executors.ops import raised_by
from tests.support.live_backend import terminate_backend
from tests.support.transaction.live_sql import (
    ALIAS,
    ScenarioError,
    backend_pid,
    current,
    insert,
    insert_sql,
    select_sql,
)

BAD_SQL = f"SELECT asyncopation_no_such_column{FROM_NO_TABLE}"
MISSING_DATABASE = "asyncopation_no_such_database"
LONE_SURROGATE = "\udc80"  # not encodable: a client side error that is no database error


class Marker:
    """A local of the scenario's frame, watched through a weak reference."""

    __slots__ = ("__weakref__",)


type Watch = Callable[[Marker], None]
type Scenario = Callable[[str, Watch], Awaitable[None]]


@dataclass(frozen=True)
class Lifetime:
    outlived: bool  # the scenario's frame outlived the dropped error
    error_type: type[BaseException]
    gc_off: bool  # the cyclic GC was off at the check


async def error_lifetime(name: str, table: str) -> Lifetime:
    """Run the scenario ``name`` with the cyclic GC off, drop its error, look for its frame."""
    refs: list[weakref.ref[Marker]] = []
    gc.collect()
    gc.disable()  # an automatic collection would free the frame and hide the cycle
    try:
        error = await raised_by(SCENARIOS[name](table, lambda marker: refs.append(_ref(marker))))
        assert error is not None, f"{name} raised nothing"
        error_type = type(error)
        del error
        await asyncio.sleep(0)
        return Lifetime(refs[0]() is not None, error_type, not gc.isenabled())
    finally:
        gc.enable()
        gc.collect()


def _ref(marker: Marker) -> weakref.ref[Marker]:
    return weakref.ref(marker)


# --------------------------------------------------------------------------- statements
async def _fetch(table: str, watch: Watch) -> None:
    marker = Marker()
    watch(marker)
    await current().fetch_all(BAD_SQL, None)


async def _execute(table: str, watch: Watch) -> None:
    marker = Marker()
    watch(marker)
    await insert("twice", table)
    await insert("twice", table)


async def _execute_many(table: str, watch: Watch) -> None:
    marker = Marker()
    watch(marker)
    await current().execute_many(insert_sql(table), [("many",), ("many",)])


async def _unencodable(table: str, watch: Watch) -> None:
    marker = Marker()
    watch(marker)
    await insert(LONE_SURROGATE, table)


async def _evaluate(table: str, watch: Watch) -> None:
    marker = Marker()
    watch(marker)
    await aq(Author.objects.extra(where=["asyncopation_no_such_column = 1"])).alist()


# --------------------------------------------------------------------------- streams
async def _stream_statement(table: str, watch: Watch) -> None:
    marker = Marker()
    watch(marker)
    async with current().stream(BAD_SQL, None, 2):
        pass


async def _stream_body(table: str, watch: Watch) -> None:
    marker = Marker()
    watch(marker)
    async with current().stream(select_sql(table), None, 2):
        raise ScenarioError("body")


async def _stream_read(table: str, watch: Watch) -> None:
    """The session is killed before the first chunk is read."""
    marker = Marker()
    watch(marker)
    async with pin(ALIAS) as executor:
        backend = await backend_pid()
        async with executor.stream(LONG_STREAM_SQL, None, 2) as chunks:
            await anext(chunks)
            await terminate_backend(backend)
            async for _ in chunks:
                pass


async def _stream_close(table: str, watch: Watch) -> None:
    """The session is killed while the stream is open, and the stream is left early."""
    marker = Marker()
    watch(marker)
    async with async_atomic():
        backend = await backend_pid()
        async with current().stream(LONG_STREAM_SQL, None, 2) as chunks:
            await anext(chunks)
            await terminate_backend(backend)


async def _stream_close_after_a_body_error(table: str, watch: Watch) -> None:
    marker = Marker()
    watch(marker)
    async with async_atomic():
        backend = await backend_pid()
        async with current().stream(LONG_STREAM_SQL, None, 2) as chunks:
            await anext(chunks)
            await terminate_backend(backend)
            raise ScenarioError("body")


# --------------------------------------------------------------------------- transactions
async def _atomic(table: str, watch: Watch) -> None:
    marker = Marker()
    watch(marker)
    async with async_atomic():
        await current().fetch_all(BAD_SQL, None)


async def _nested_atomic(table: str, watch: Watch) -> None:
    marker = Marker()
    watch(marker)
    async with async_atomic(), async_atomic():
        await insert("nested", table)
        await insert("nested", table)


async def _killed_statement(table: str, watch: Watch) -> None:
    marker = Marker()
    watch(marker)
    async with async_atomic():
        await terminate_backend(await backend_pid())
        await current().fetch_all(SELECT_1, None)


async def _killed_commit(table: str, watch: Watch) -> None:
    marker = Marker()
    watch(marker)
    async with async_atomic():
        await terminate_backend(await backend_pid())


# --------------------------------------------------------------------------- opening, borrowing
def _driver(**kwargs: Any) -> Any:
    """A driver of its own on the test database, not opened yet."""
    if VENDOR == "postgresql":
        from tests.support.drivers import build_driver

        return build_driver(**kwargs)
    if VENDOR == "oracle":
        from tests.support.oracle_live import built_driver

        return built_driver(**kwargs)
    from tests.support.mysql_env import build_my_driver

    return build_my_driver(**kwargs)


async def _open(table: str, watch: Watch) -> None:
    marker = Marker()
    watch(marker)
    await _driver(overrides={"NAME": MISSING_DATABASE}).open()


async def _open_several_attempts(table: str, watch: Watch) -> None:
    """Two hosts (a name with two addresses is the same): psycopg tries each, keeps both errors
    and raises a third one. PostgreSQL only."""
    marker = Marker()
    watch(marker)
    await _driver(overrides={"NAME": MISSING_DATABASE, "HOST": "127.0.0.1,127.0.0.1"}).open()


async def _borrow_timeout_while_handling(table: str, watch: Watch) -> None:
    """The timeout comes while the caller handles an error of its own."""
    marker = Marker()
    watch(marker)
    driver = _driver(pool={"min_size": 1, "max_size": 1, "timeout": 0.1})
    await driver.open()
    try:
        async with driver.connection():
            try:
                raise ScenarioError("handled")
            except ScenarioError:
                async with driver.connection():
                    pass
    finally:
        await driver.close()


async def _hold_then_close(driver: Any, held: asyncio.Event) -> None:
    """Borrow the only connection, and close the driver once another borrow waits for it."""
    async with driver.connection():
        held.set()
        async with asyncio.timeout(5):
            while driver.pool_stats().waiting == 0:  # noqa: ASYNC110 - the pool has no event for it
                await asyncio.sleep(0.01)
        await driver.close()


async def _borrow_while_the_pool_closes(table: str, watch: Watch) -> None:
    marker = Marker()
    watch(marker)
    driver = _driver(pool={"min_size": 1, "max_size": 1, "timeout": 5})
    await driver.open()
    held = asyncio.Event()
    holder = asyncio.ensure_future(_hold_then_close(driver, held))
    await held.wait()
    try:
        async with driver.connection():
            pass
    finally:
        await holder


async def _borrow_timeout(table: str, watch: Watch) -> None:
    marker = Marker()
    watch(marker)
    driver = _driver(pool={"min_size": 1, "max_size": 1, "timeout": 0.1})
    await driver.open()
    try:
        async with driver.connection(), driver.connection():
            pass
    finally:
        await driver.close()


# A result that does not fit in the socket buffers, so that the reads after the kill fail.
LONG_STREAM_SQL = {
    "postgresql": "SELECT repeat('x', 10000) FROM generate_series(1, 20000)",
    "mysql": (
        "WITH RECURSIVE n AS (SELECT 1 AS i UNION ALL SELECT i + 1 FROM n WHERE i < 1000) "
        "SELECT REPEAT('x', 10000) FROM n JOIN (SELECT 1 FROM n LIMIT 20) AS m"
    ),
    "mariadb": "SELECT REPEAT('x', 10000) FROM seq_1_to_20000",
    "oracle": "SELECT RPAD('x', 4000, 'x') FROM DUAL CONNECT BY LEVEL <= 50000",
}[VENDOR]

SCENARIOS: dict[str, Scenario] = {
    "fetch": _fetch,
    "execute": _execute,
    "execute-many": _execute_many,
    "unencodable-parameter": _unencodable,
    "evaluate": _evaluate,
    "stream-statement": _stream_statement,
    "stream-body": _stream_body,
    "stream-read": _stream_read,
    "stream-close": _stream_close,
    "stream-close-after-a-body-error": _stream_close_after_a_body_error,
    "atomic": _atomic,
    "nested-atomic": _nested_atomic,
    "killed-statement": _killed_statement,
    "killed-commit": _killed_commit,
    "open": _open,
    "open-several-attempts": _open_several_attempts,
    "borrow-timeout": _borrow_timeout,
    "borrow-while-the-pool-closes": _borrow_while_the_pool_closes,
    "borrow-timeout-while-handling": _borrow_timeout_while_handling,
}

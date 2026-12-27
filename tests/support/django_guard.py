"""Statements on Django's own connections beside a block of ours (ADR-0016, unit tests): real connections of
Django's SQLite backend, so the signal, the wrapper list and the cursor are Django's."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import gc
import warnings
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from typing import Any

from asgiref.sync import _restore_context, sync_to_async
from django.db.backends.signals import connection_created
from django.db.utils import ConnectionHandler

from asyncopation import (
    TransactionEscapeError,
    TransactionEscapeWarning,
    allow_django_connection,
    async_atomic,
)
from asyncopation.connection import configure, django_guard, registry
from asyncopation.connection.executor import block_open
from asyncopation.testing import rolled_back

WRITE = "INSERT INTO t (n) VALUES (1)"
READ = 'SELECT COUNT(*) FROM "t"'


def django_connection(alias: str = "default") -> Any:
    """A new connection object of Django, not connected yet, with the check installed."""
    django_guard.install()
    handler = ConnectionHandler(
        {
            name: {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
            for name in ("default", "other")
        }
    )
    connection: Any = handler.create_connection(alias)
    connection.inc_thread_sharing()  # each `asyncio.to_thread` may take another thread
    return connection


def _disconnect(connection: Any) -> None:
    """``connection.close()`` keeps an in-memory database open."""
    connection.connection.close()
    connection.connection = None


@dataclass(frozen=True)
class Ran:
    error: type[BaseException] | None
    warnings: list[str]
    rows: int  # in the table afterwards
    file: str = ""  # that the first warning names


def _run(connection: Any, sql: Any) -> tuple[type[BaseException] | None, list[Any]]:
    """What a synchronous caller sees, in a thread."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            with connection.cursor() as cursor:
                cursor.execute(sql)
        except TransactionEscapeError as error:
            return type(error), caught
    return None, caught


class Beside:
    """One connection of Django with a table ``t``."""

    def __init__(self, alias: str = "default") -> None:
        self.connection = django_connection(alias)

    async def execute(self, sql: Any) -> Ran:
        """``sql`` in a thread with a copy of the caller's Context, as ``sync_to_async`` runs it."""
        error, caught = await asyncio.to_thread(_run, self.connection, sql)
        first = caught[0].filename if caught else ""
        return Ran(error, [str(w.message) for w in caught], 0, first)

    async def __aenter__(self) -> Beside:
        await self._outside("CREATE TABLE t (n integer)")
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await asyncio.to_thread(_disconnect, self.connection)

    async def _outside(self, sql: str) -> Any:
        def run() -> Any:
            with allow_django_connection(), self.connection.cursor() as cursor:
                return cursor.execute(sql).fetchall()

        return await asyncio.to_thread(run)

    async def rows(self) -> int:
        return (await self._outside(READ))[0][0]


async def _in_the_block(beside: Beside, sql: str) -> Ran:
    async with async_atomic():
        return await beside.execute(sql)


async def _before_a_block(beside: Beside, sql: str) -> Ran:
    ran = await beside.execute(sql)
    async with async_atomic():
        return ran


async def _after_the_block(beside: Beside, sql: str) -> Ran:
    async with async_atomic():
        pass
    return await beside.execute(sql)


async def _in_a_savepoint(beside: Beside, sql: str) -> Ran:
    async with async_atomic(), async_atomic():
        return await beside.execute(sql)


async def _in_a_child_task(beside: Beside, sql: str) -> Ran:
    async with async_atomic():
        return await asyncio.create_task(beside.execute(sql))


async def _in_a_task_that_outlives_the_block(beside: Beside, sql: str) -> Ran:
    ended = asyncio.Event()

    async def later() -> Ran:
        await ended.wait()
        return await beside.execute(sql)

    async with async_atomic():
        task = asyncio.create_task(later())
    ended.set()
    return await task


async def _in_a_task_beside_the_block(beside: Beside, sql: str) -> Ran:
    opened, done = asyncio.Event(), asyncio.Event()

    async def block() -> None:
        async with async_atomic():
            opened.set()
            await done.wait()

    task = asyncio.create_task(block())
    await opened.wait()
    ran = await beside.execute(sql)
    done.set()
    await task
    return ran


async def _allowed(beside: Beside, sql: str) -> Ran:
    async with async_atomic():
        with allow_django_connection():
            return await beside.execute(sql)


async def _after_it_was_allowed(beside: Beside, sql: str) -> Ran:
    async with async_atomic():
        with contextlib.suppress(ValueError), allow_django_connection():
            raise ValueError
        return await beside.execute(sql)


async def _allowed_beside_a_use_that_ended(beside: Beside, sql: str) -> Ran:
    """Two uses in one Context (the async receivers of a signal): the first ends while the second is on."""
    async with async_atomic():
        first, second = allow_django_connection(), allow_django_connection()
        first.__enter__()
        with second:
            first.__exit__(None, None, None)
            return await beside.execute(sql)


async def _after_overlapping_uses(beside: Beside, sql: str) -> Ran:
    async with async_atomic():
        first, second = allow_django_connection(), allow_django_connection()
        first.__enter__()
        second.__enter__()
        first.__exit__(None, None, None)
        second.__exit__(None, None, None)
        return await beside.execute(sql)


async def _after_a_write_back(beside: Beside, sql: str) -> Ran:
    """A Context copied while it was allowed is written back after it, as asgiref does at the end of a call."""
    async with async_atomic():
        with allow_django_connection():
            copied = contextvars.copy_context()
        _restore_context(copied)
        return await beside.execute(sql)


async def _in_a_task_that_outlives_the_permission(beside: Beside, sql: str) -> Ran:
    ended = asyncio.Event()

    async def later() -> Ran:
        await ended.wait()
        return await beside.execute(sql)

    async with async_atomic():
        with allow_django_connection():
            task = asyncio.create_task(later())
        ended.set()
        return await task


async def _in_a_test(beside: Beside, sql: str) -> Ran:
    async with rolled_back():
        return await beside.execute(sql)


async def _in_another_context_during_a_test(beside: Beside, sql: str) -> Ran:
    """As a fixture and its test, which share no Context."""
    async with rolled_back():
        return await asyncio.create_task(beside.execute(sql), context=contextvars.Context())


async def _allowed_in_a_test(beside: Beside, sql: str) -> Ran:
    async with rolled_back():
        with allow_django_connection():
            return await beside.execute(sql)


async def _after_a_test(beside: Beside, sql: str) -> Ran:
    async with rolled_back():
        pass
    return await beside.execute(sql)


async def _between_the_tests_of_a_class(beside: Beside, sql: str) -> Ran:
    with django_guard.as_if_in_a_block(["default"]), django_guard.as_if_in_a_block(["default"]):
        pass
    with django_guard.as_if_in_a_block(["default"]):
        return await beside.execute(sql)


async def _after_a_class_of_tests(beside: Beside, sql: str) -> Ran:
    with contextlib.suppress(ValueError), django_guard.as_if_in_a_block(["default"]):
        raise ValueError
    return await beside.execute(sql)


PLACES: dict[str, Callable[[Beside, str], Any]] = {
    "in the block": _in_the_block,
    "in a savepoint": _in_a_savepoint,
    "in a child task": _in_a_child_task,
    "before a block": _before_a_block,
    "after the block": _after_the_block,
    "in a task that outlives the block": _in_a_task_that_outlives_the_block,
    "in a task beside the block": _in_a_task_beside_the_block,
    "allowed": _allowed,
    "after it was allowed": _after_it_was_allowed,
    "allowed beside a use that ended": _allowed_beside_a_use_that_ended,
    "after overlapping uses": _after_overlapping_uses,
    "after a write-back of the permission": _after_a_write_back,
    "in a task that outlives the permission": _in_a_task_that_outlives_the_permission,
    "in a test": _in_a_test,
    "in another Context during a test": _in_another_context_during_a_test,
    "allowed in a test": _allowed_in_a_test,
    "after a test": _after_a_test,
    "between the tests of a class": _between_the_tests_of_a_class,
    "after a class of tests": _after_a_class_of_tests,
}


def permissions_left_after_a_use() -> int:
    """How many a long-running task collects per use."""

    def use() -> int:
        with allow_django_connection():
            pass
        return len(django_guard._permits.get())

    return contextvars.copy_context().run(use)


async def django_runs(sql: Any, place: str, *, alias: str = "default") -> Ran:
    """``sql`` on Django's connection to ``alias`` at a ``place`` relative to a block of ``default``."""
    async with Beside(alias) as beside:
        ran = await PLACES[place](beside, sql)
        return Ran(ran.error, ran.warnings, await beside.rows(), ran.file)


def wrappers_after(steps: str) -> tuple[list[str], list[str]]:
    """The names in a connection's wrapper list during and after ``steps``."""
    connection = django_connection()

    def user_s(execute: Any, *args: Any) -> Any:
        return execute(*args)

    def names() -> list[str]:
        return [wrapper.__name__ for wrapper in connection.execute_wrappers]

    with connection.execute_wrapper(user_s):
        connection.ensure_connection()
        if steps == "reconnect":
            _disconnect(connection)
            connection.ensure_connection()
        during = names()
    _disconnect(connection)
    return during, names()


def wrappers_of_a_copy() -> list[str]:
    """The names in the wrapper list of ``connection.copy()``, once it is connected."""
    connection = django_connection()
    connection.ensure_connection()
    copied = connection.copy("other")
    copied.ensure_connection()
    names = [wrapper.__name__ for wrapper in copied.execute_wrappers]
    _disconnect(copied)
    _disconnect(connection)
    return names


async def the_line_that_awaits_a_read(sql: str) -> None:
    """A read through ``sync_to_async`` in a block, with the warning turned into an error."""
    async with Beside() as beside:

        def read() -> None:
            with beside.connection.cursor() as cursor:
                cursor.execute(sql)

        with warnings.catch_warnings():
            warnings.simplefilter("error", TransactionEscapeWarning)
            async with async_atomic():
                await sync_to_async(read)()


def open_before_and_after_its_loop_closed() -> tuple[bool, bool]:
    """``block_open()`` in the Context of a block whose loop is closed before the block ends."""
    loop, context = asyncio.new_event_loop(), contextvars.copy_context()

    async def generator() -> AsyncGenerator[None]:
        async with async_atomic():
            yield

    async def first(steps: AsyncGenerator[None]) -> None:
        await anext(steps)

    steps = generator()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # the generator is never closed
        loop.run_until_complete(loop.create_task(first(steps), context=context))
        before = context.run(block_open, "default")
        loop.close()
        after = context.run(block_open, "default")
        del steps
        gc.collect()
    registry.purge_closed_loops()
    registry.take_leaked()  # left open on purpose
    return before, after


def wrappers_after_configure() -> list[str]:
    """The names in the wrapper list of a connection opened after ``configure()``, when nothing hooked the check in
    before."""
    uid: Any = django_guard._checked
    connection_created.disconnect(dispatch_uid=uid)
    try:
        configure()
        handler = ConnectionHandler(
            {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
        )
        connection: Any = handler.create_connection("default")
        connection.ensure_connection()
        names = [wrapper.__name__ for wrapper in connection.execute_wrappers]
        _disconnect(connection)
        return names
    finally:
        django_guard.install()


def permission_used_twice() -> None:
    permission = allow_django_connection()
    with permission:
        pass
    with permission:
        pass


def permission_as_a_decorator() -> None:
    decorator: Any = allow_django_connection()

    @decorator
    async def write() -> None: ...


def error_raised_while_allowed() -> None:
    with allow_django_connection():
        raise ValueError("inside")

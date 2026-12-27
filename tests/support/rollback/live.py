"""``rolled_back()`` on the live database (ADR-0025). What another session sees is read on Django's connection
(``committed_names()``, ``in_sync()``)."""

from __future__ import annotations

import asyncio
import contextvars
import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
from functools import partial
from typing import Any

from asgiref.testing import ApplicationCommunicator
from django.core.asgi import get_asgi_application
from django.db import connections, transaction
from django.test import (
    AsyncClient,  # ty: ignore[missing-module-member] - missing from django-types
    override_settings,
)

import asyncopation
from asyncopation import async_atomic, intercept, on_commit
from asyncopation.connection import registry
from asyncopation.connection.executor import current_executor
from asyncopation.connection.lifecycle import ensure_driver
from asyncopation.testing import rolled_back
from harness.catalog.models import Author, Book, Order, Tag
from tests.support.aio import gather_or_stop_all, wait_until
from tests.support.executors.ops import raised_by
from tests.support.live_backend import (
    IS_ORACLE,
    VENDOR,
    poll_server,
    series_sql,
    slow_sql,
    statements_running,
    terminate_backend,
    waits_for_a_lock,
)
from tests.support.oracle_admin import SESSION_OF_ORACLE, end_oracle_session
from tests.support.seeded import in_sync
from tests.support.transaction.live_aliases import OTHER
from tests.support.transaction.live_sql import (
    ALIAS,
    BACKEND_PID_SQL,
    SLEEP_SQL,
    ScenarioError,
    backend_pid,
    committed_names,
    current,
    insert,
    insert_sql,
    sleep_statement,
    visible_names,
)


@dataclass(frozen=True)
class Seen:
    inside: list[str]
    outside: list[str]
    """What another session saw meanwhile."""
    after: list[str]


async def seen(table: str, steps: Callable[[], Awaitable[Any]]) -> Seen:
    async with rolled_back():
        await steps()
        inside, other = await visible_names(table), await committed_names(table)
    return Seen(inside, other, await committed_names(table))


# -- who takes part ------------------------------------------------------------------------------
async def _setup_task(table: str) -> None:
    await asyncio.create_task(insert("setup", table))
    await insert("test", table)


async def _gather(table: str) -> None:
    await asyncio.gather(*(insert(f"g{number}", table) for number in range(10)))


async def _task_group(table: str) -> None:
    async def block(number: int) -> None:
        async with async_atomic():
            await insert(f"b{number}", table)
            await visible_names(table)

    async with asyncio.TaskGroup() as group:
        for number in range(3):
            group.create_task(block(number))


async def _empty_context(table: str) -> None:
    await asyncio.create_task(insert("empty", table), context=contextvars.Context())


async def _hook(table: str) -> None:
    async with async_atomic(durable=True):
        await insert("block", table)
        await on_commit(partial(insert, "hook", table))


async def _after_a_failed_statement(table: str) -> None:
    await insert("a", table)
    error = await raised_by(insert("a", table))
    assert isinstance(error, Exception), error
    await insert("b", table)


async def _after_a_failed_block(table: str) -> None:
    await insert("a", table)

    async def block() -> None:
        async with async_atomic():
            await insert("gone", table)
            raise ScenarioError

    await raised_by(block())


async def _after_a_failed_array(table: str) -> None:
    await raised_by(current().execute_many(insert_sql(table), [("a",), ("b",), ("a",)]))
    await insert("c", table)


async def _stream_with_writes(table: str) -> None:
    async with current().stream(series_sql(5), None, 2) as chunks:
        async for chunk in chunks:
            await asyncio.gather(*(insert(f"n{number}", table) for (number,) in chunk))


async def _stream_left_early_in_a_block(table: str) -> None:
    async def rows() -> Any:
        async with current().stream(series_sql(50), None, 2) as chunks:
            async for chunk in chunks:
                yield chunk

    async with async_atomic():
        async with aclosing(rows()) as chunks:
            async for _ in chunks:
                break
        await insert("in the block", table)
    await insert("after it", table)


async def _stream_open_at_the_end_of_a_block(table: str) -> None:
    async def rows() -> Any:
        async with current().stream(series_sql(50), None, 2) as chunks:
            async for chunk in chunks:
                yield chunk

    chunks = rows()
    async with async_atomic():
        await insert("in the block", table)
        await anext(chunks)
    await insert("after it", table)
    await raised_by(chunks.aclose())


async def _interceptor(table: str) -> None:
    async def audited(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        result = await execute(sql, params, many, context)
        if "INSERT" in sql and "audit" not in params:
            await insert("audit", table)
        return result

    with intercept(audited):
        await insert("a", table)


async def _close_and_setup(table: str) -> None:
    await insert("a", table)
    await asyncopation.close()
    await insert("b", table)
    await asyncopation.setup()
    await insert("c", table)


async def _cancelled_waiter(table: str) -> None:
    entered = asyncio.Event()
    go_on = asyncio.Event()

    async def holder() -> None:
        async with async_atomic():
            await insert("a", table)
            entered.set()
            await go_on.wait()

    holding = asyncio.create_task(holder())
    await entered.wait()
    waiting = asyncio.create_task(insert("never", table))
    await asyncio.sleep(0)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    go_on.set()
    await holding
    await insert("b", table)


STEPS: dict[str, Callable[[str], Awaitable[None]]] = {
    "setup task": _setup_task,
    "gather": _gather,
    "blocks of a task group": _task_group,
    "empty context": _empty_context,
    "durable block with a hook": _hook,
    "failed statement": _after_a_failed_statement,
    "failed block": _after_a_failed_block,
    "failed array": _after_a_failed_array,
    "stream with writes": _stream_with_writes,
    "stream left early": _stream_left_early_in_a_block,
    "stream open at the end of a block": _stream_open_at_the_end_of_a_block,
    "interceptor": _interceptor,
    "close and setup": _close_and_setup,
    "cancelled waiter": _cancelled_waiter,
}


async def rows_of(step: str, table: str) -> Seen:
    return await seen(table, partial(STEPS[step], table))


# -- constraints -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Violation:
    error: str | None
    statement_returned: bool
    left: int


async def _violate(*, in_a_block: bool) -> Violation:
    returned = False

    async def write() -> None:
        nonlocal returned
        await Book.aobjects.acreate(title="rolled-back", author_id=-1, price=1, pages=1)
        returned = True

    async def block() -> None:
        async with async_atomic():
            await write()

    error = await raised_by(block() if in_a_block else write())
    left = await Book.aobjects.filter(title="rolled-back").acount()
    return Violation(None if error is None else type(error).__name__, returned, left)


async def wrong_foreign_key(*, in_a_block: bool, after_a_block: bool) -> tuple[Violation, ...]:
    """In production, and in a test. With ``after_a_block``, after another block was undone."""

    async def undone() -> None:
        async with async_atomic():
            raise ScenarioError

    production = await _violate(in_a_block=in_a_block)
    async with rolled_back():
        if after_a_block:
            await raised_by(undone())
        return production, await _violate(in_a_block=in_a_block)


@dataclass(frozen=True)
class Difference:
    production: str | None
    """The error of the block."""
    production_failed_at: str
    test: str | None
    test_failed_at: str


async def swallowed_error(table: str) -> Difference:
    """A block catches the error of a statement and goes on to its end."""

    async def block(steps: list[str]) -> None:
        async with async_atomic():
            await insert("a", table)
            await raised_by(insert("a", table))
            steps.append("end")

    return await _difference(block)


async def immediate_constraint(table: str) -> Difference:
    """A constraint that is deferrable and initially immediate is violated."""
    other = f"{table}_2"
    create = f"CREATE TABLE {other} (n integer UNIQUE DEFERRABLE INITIALLY IMMEDIATE)"

    async def block(steps: list[str]) -> None:
        async with async_atomic():
            await current().execute(f"INSERT INTO {other} VALUES (1)", None)
            await current().execute(f"INSERT INTO {other} VALUES (1)", None)
            steps.append("end")

    await in_sync(partial(_run_sql, create))
    try:
        return await _difference(block)
    finally:
        await asyncopation.close()
        await in_sync(partial(_drop_second_table, table))


async def _difference(block: Callable[[list[str]], Awaitable[None]]) -> Difference:
    found: list[Any] = []
    for in_a_test in (False, True):
        steps = ["statement"]
        if in_a_test:
            async with rolled_back():
                error = await raised_by(block(steps))
        else:
            error = await raised_by(block(steps))
        found += [None if error is None else type(error).__name__, steps[-1]]
    return Difference(*found)


def _run_sql(sql: str) -> None:
    with connections[ALIAS].cursor() as cursor:
        cursor.execute(sql)


async def update_in_the_body_of_aiterator() -> tuple[list[str], list[str]]:
    """The names in the test, and those that stayed."""
    names = Tag.objects.filter(name__startswith="rolled-back").values_list("name", flat=True)
    async with rolled_back():
        for number in range(5):
            await Tag.aobjects.acreate(name=f"rolled-back {number}")
        tags = Tag.aobjects.filter(name__startswith="rolled-back").order_by("name")
        async for tag in tags.aiterator(chunk_size=2):
            await Tag.aobjects.filter(pk=tag.pk).aupdate(name=f"{tag.name}!")
        inside = [tag.name for tag in await tags.alist()]
    return inside, await in_sync(partial(list, names))


# -- losing the transaction --------------------------------------------------------------------------
async def _cancelled(table: str) -> BaseException | None:
    task = asyncio.create_task(raised_by(sleep_statement()))
    await asyncio.sleep(0.3)
    task.cancel()
    return await task


async def _terminated(table: str) -> BaseException | None:
    session = await backend_pid()
    await terminate_backend(session)
    return await raised_by(visible_names(table))


async def _committed(table: str) -> BaseException | None:
    return await raised_by(current().execute("COMMIT", None))


async def _created_a_table(table: str) -> BaseException | None:
    return await raised_by(current().execute(f"CREATE TABLE {table}_2 (n integer)", None))


async def _failed_to_create_a_table(table: str) -> BaseException | None:
    return await raised_by(current().execute(f"CREATE TABLE {table} (n integer)", None))


async def _deadlock(table: str) -> BaseException | None:
    """A second session changes ``y`` and more, we change ``x`` and wait for ``y``, then it wants ``x``: the server ends
    ours, which began to wait first and has changed less."""
    changed = asyncio.Event()
    loop = asyncio.get_running_loop()
    session = await backend_pid()
    theirs: list[int] = []

    async def we_wait() -> None:
        await poll_server(partial(waits_for_a_lock, session), within=15)

    def second_session() -> None:
        with transaction.atomic(using=ALIAS), connections[ALIAS].cursor() as cursor:
            if IS_ORACLE:
                cursor.execute(f"SELECT {SESSION_OF_ORACLE} FROM DUAL")
                row = cursor.fetchone()
                assert row is not None
                theirs.append(int(row[0]))
            for number in range(20):
                cursor.execute(insert_sql(table), [f"weight{number}"])
            cursor.execute(_CHANGE.format(table), ["y"])
            loop.call_soon_threadsafe(changed.set)
            asyncio.run_coroutine_threadsafe(we_wait(), loop).result(20)
            cursor.execute(_CHANGE.format(table), ["x"])
            transaction.set_rollback(True, using=ALIAS)

    async def ours() -> None:
        # In a block, whose end gives ``x`` back: PostgreSQL undoes only the statement.
        async with async_atomic():
            await current().execute(_CHANGE.format(table), ("x",))
            await changed.wait()
            await current().execute(_CHANGE.format(table), ("y",))

    other = asyncio.create_task(in_sync(second_session))
    if not IS_ORACLE:
        both = [asyncio.create_task(raised_by(ours())), other]
        return (await gather_or_stop_all(both, within=30))[0]
    # Oracle wakes a session that waits for a row when the transaction ends, not when it is rolled back to a savepoint.
    try:
        async with asyncio.timeout(30):
            return await raised_by(ours())
    finally:
        await end_oracle_session(theirs[0])
        await raised_by(other)


_CHANGE = "UPDATE {} SET name = name WHERE name = %s"

LOSSES: dict[str, Callable[[str], Awaitable[BaseException | None]]] = {
    "cancelled statement": _cancelled,
    "terminated session": _terminated,
    "raw COMMIT": _committed,
    "CREATE TABLE": _created_a_table,
    "failed CREATE TABLE": _failed_to_create_a_table,
    "deadlock": _deadlock,
}


@asynccontextmanager
async def entered(
    timeout: float = 5.0,  # noqa: ASYNC109 - of rolled_back()
) -> AsyncGenerator[Callable[[], Awaitable[BaseException | None]]]:
    """``rolled_back()``, and a function that leaves it and gives its error. A failed helper leaves it too: its
    transaction would block the DROP TABLE of the fixture."""
    context = rolled_back(timeout=timeout)
    await context.__aenter__()
    left = False

    async def leave() -> BaseException | None:
        nonlocal left
        left = True
        return await raised_by(context.__aexit__(None, None, None))

    try:
        yield leave
    finally:
        if not left:
            await leave()


@dataclass(frozen=True)
class Lost:
    first: BaseException | None
    later: BaseException | None
    """What the next query raised."""
    leaving: BaseException | None
    after: list[str]
    """What stayed in the table."""
    next_test: list[str]
    """What a new ``rolled_back()`` sees of what it wrote itself."""


async def lose(how: str, table: str) -> Lost:
    """``x`` and ``y`` are committed before the test, which writes ``test``."""
    await in_sync(partial(_commit_names, table, ["x", "y"]))
    await asyncopation.setup()
    try:
        async with entered() as leave:
            await insert("test", table)
            first = await LOSSES[how](table)
            later = await raised_by(visible_names(table))
            leaving = await leave()
        after = await committed_names(table)
        async with rolled_back():
            await insert("next", table)
            own = await visible_names(table)
    finally:
        await in_sync(partial(_drop_second_table, table))
    return Lost(first, later, leaving, after, [name for name in own if name == "next"])


def _commit_names(table: str, names: list[str]) -> None:
    with connections[ALIAS].cursor() as cursor:
        for name in names:
            cursor.execute(insert_sql(table), [name])


def _drop_second_table(table: str) -> None:
    connection = connections[ALIAS]
    with connection.cursor() as cursor:
        if f"{table}_2" in connection.introspection.table_names(cursor):
            cursor.execute(f"DROP TABLE {table}_2")


async def lost_in_a_block(table: str) -> tuple[BaseException | None, list[str]]:
    """The code under test catches the cancellation inside its block and leaves it normally: its hook must not run."""
    ran: list[str] = []

    async def block() -> None:
        async with async_atomic():
            await on_commit(partial(ran.append, "hook"))
            await _cancelled_here(table)

    async with entered() as leave:
        error = await raised_by(block())
        await leave()
    return error, ran


CALLS_OF_A_BLOCK = {"postgresql": 8, "oracle": 6}.get(VENDOR, 10)
"""How often ``cancelled_in_call()`` goes to the server. Oracle has no RELEASE SAVEPOINT."""


def _cancel_in_call(number: int, task: Callable[[], asyncio.Task[Any]]) -> list[bool]:
    """Cancel ``task`` while the connection of the test is in its ``number``-th call from now on that goes to the server.
    The list gets, for each, whether the cancel met it."""
    entry = registry.entry(ALIAS, asyncio.get_running_loop())
    assert entry is not None
    front: Any = entry.driver
    send, calls = front._send, list[bool]()

    async def cancelled_here(name: str, *args: Any) -> Any:
        if IS_ORACLE and name == "release_savepoint":
            return await send(name, *args)
        calls.append(False)
        if len(calls) == number:
            task().cancel()
        try:
            return await send(name, *args)
        except asyncio.CancelledError:
            calls[-1] = True
            raise

    front._send = cancelled_here
    return calls


@dataclass(frozen=True)
class CancelledCall:
    error: BaseException | None
    calls: list[bool]
    later: BaseException | None
    """What the next query raised."""
    leaving: BaseException | None
    stayed: list[str]
    next_test: list[str]


async def cancelled_in_call(table: str, number: int) -> CancelledCall:
    """A block with a few statements is cancelled inside one of its calls."""

    async def block() -> None:
        async with async_atomic():
            await insert("a", table)
            async with async_atomic():
                await insert("b", table)

    async with entered() as leave:
        calls = _cancel_in_call(number, lambda: task)
        task = asyncio.create_task(raised_by(block()))
        error = await task
        met = calls[:number]
        later = await raised_by(visible_names(table))
        leaving = await leave()
    stayed = await committed_names(table)
    async with rolled_back():
        await insert("next", table)
        return CancelledCall(error, met, later, leaving, stayed, await visible_names(table))


@dataclass(frozen=True)
class DiscardedUnderAStatement:
    error: BaseException | None
    """Of the statement that ran: none when it came to its own end."""
    is_another_session: bool
    """The next borrower has one of its own."""
    committed: list[str]


async def discarded_under_a_statement(table: str) -> DiscardedUnderAStatement:
    """What ``rolled_back()`` does with a connection whose statement does not end when it is cancelled."""
    driver = await ensure_driver(ALIAS)
    async with driver.connection() as connection:
        await connection.begin()
        await connection.execute(insert_sql(table), ("discarded",))
        session = (await connection.fetch_all(BACKEND_PID_SQL, None))[0][0]
        # Short: the server runs it to its end, with the lock that the DROP TABLE after the test waits for.
        slow = asyncio.create_task(raised_by(connection.fetch_all(SLEEP_SQL, (2,))))
        await asyncio.sleep(0.3)
        await connection.discard()
    other = await backend_pid()  # the pool lends a new connection at once
    await asyncio.wait({slow}, timeout=10)
    slow.cancel()
    return DiscardedUnderAStatement(await slow, other != session, await committed_names(table))


async def _cancelled_here(table: str) -> None:
    try:
        async with asyncio.timeout(0.3):
            await sleep_statement()
    except TimeoutError:
        pass


# -- leaving ------------------------------------------------------------------------------------------
async def leave_during_a_statement(table: str) -> tuple[BaseException | None, list[str], int]:
    """A task that the test did not await runs a slow statement: the error, what stayed, and the connections in use."""
    marker = f"rolled-back-{table}"
    await asyncopation.setup()

    async def runs() -> bool:
        return await statements_running(marker) > 0

    async with entered(timeout=0.3) as leave:
        await insert("test", table)
        task = asyncio.create_task(
            raised_by(current().fetch_all(slow_sql(marker, 5), None)), name="left running"
        )
        await poll_server(runs)
        error = await leave()
        await task

    async def settled() -> bool:
        return registry.pool_stats(ALIAS).in_use == 0

    await wait_until(settled)
    return error, await committed_names(table), registry.in_flight(ALIAS)


# -- other sessions --------------------------------------------------------------------------------------
async def query_of_another_alias(table: str) -> tuple[BaseException | None, list[str]]:
    async def run() -> None:
        async with rolled_back():
            await asyncopation.setup()  # may open it
            await current_executor(OTHER).execute(insert_sql(table), ("other",))

    return await raised_by(run()), await committed_names(table)


async def both_aliases(table: str) -> tuple[list[str], list[str], list[str]]:
    """Two sessions, both rolled back: what each saw, and what stayed."""
    async with rolled_back(ALIAS, OTHER):
        await insert("default", table)
        await current_executor(OTHER).execute(insert_sql(table), ("other",))
        select = f"SELECT name FROM {table} ORDER BY name"
        other = [row[0] for row in await current_executor(OTHER).fetch_all(select, None)]
        own = await visible_names(table)
    return own, other, await committed_names(table)


async def query_from_another_loop(table: str) -> tuple[BaseException | None, list[str]]:
    async def run() -> None:
        async with rolled_back():
            await asyncio.to_thread(asyncio.run, insert("thread", table))

    return await raised_by(run()), await committed_names(table)


# -- requests ---------------------------------------------------------------------------------------------
class SynchronousMiddleware:
    """One that knows no async, so Django runs the view in another task than the one that asked."""

    sync_capable, async_capable = True, False

    def __init__(self, get_response: Any) -> None:
        self.get_response = get_response

    def __call__(self, request: Any) -> Any:
        return self.get_response(request)


async def _by_async_client(body: str) -> int:
    response = await AsyncClient().post(ORDERS, body, content_type="application/json")
    return response.status_code


async def _behind_a_synchronous_middleware(body: str) -> int:
    with override_settings(MIDDLEWARE=[f"{__name__}.SynchronousMiddleware"]):
        return await _by_async_client(body)


async def _by_communicator(body: str) -> int:
    """asgiref starts the application in an empty Context."""
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "path": ORDERS,
        "query_string": b"",
        "headers": [(b"content-type", b"application/json"), (b"host", b"testserver")],
    }
    with override_settings(ALLOWED_HOSTS=["*"]):
        server = ApplicationCommunicator(get_asgi_application(), scope)
        await server.send_input({"type": "http.request", "body": body.encode()})
        status = (await server.receive_output(5))["status"]
        await server.receive_output(5)
        await server.wait(5)
    return status


ORDERS = "/aopt/orders/"
CLIENTS: dict[str, Callable[[str], Awaitable[int]]] = {
    "AsyncClient": _by_async_client,
    "synchronous middleware": _behind_a_synchronous_middleware,
    "ApplicationCommunicator": _by_communicator,
}


@dataclass(frozen=True)
class Requested:
    status: int
    inside: int
    """The orders that the test sees."""
    outside: int
    after: int


async def request(client: str) -> Requested:
    """The view creates an order in ``async_atomic`` blocks for a book that only the test has."""
    async with rolled_back():
        author = await Author.aobjects.acreate(name="rolled-back", email="rolled-back@example.com")
        book = await Book.aobjects.acreate(title="rolled-back", author=author, price=1, pages=1)
        status = await CLIENTS[client](json.dumps({"book": book.pk, "quantity": 3}))
        inside = await Order.aobjects.filter(book=book).acount()
        outside = await in_sync(Order.objects.count)
    return Requested(status, inside, outside, await in_sync(Order.objects.count))

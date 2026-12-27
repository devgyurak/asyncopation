"""``RollbackDriver`` in front of a recording driver: what reaches the connection, and who waits for it."""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from functools import partial
from types import SimpleNamespace
from typing import Any, cast

from asyncopation.drivers.base import Capabilities, PoolStats
from asyncopation.testing import RecordingDriver, rollback_driver
from asyncopation.testing.rollback_driver import TRAITS, RollbackDriver
from tests.support.aio import yield_to_the_loop
from tests.support.executors.fakes import GatedDriver, LostConnection, opened_gated_driver
from tests.support.executors.ops import raised_by

ENGINES = {
    "postgresql": "django.db.backends.postgresql",
    "mysql": "django.db.backends.mysql",
    "oracle": "django.db.backends.oracle",
}
_SHORT = {
    "SET CONSTRAINTS ALL IMMEDIATE": "immediate",
    "SET CONSTRAINTS ALL DEFERRED": "deferred",
}
_NAMES = {
    "savepoint": "save",
    "release_savepoint": "release",
    "rollback_to_savepoint": "undo",
}


def log(real: GatedDriver) -> list[str]:
    """What reached the connection, in short: ``save t1`` for ``SAVEPOINT asyncopation_t1``."""
    lines = []
    for statement in real.statements:
        sql = statement.sql
        if statement.kind in _NAMES:
            lines.append(f"{_NAMES[statement.kind]} {str(sql).removeprefix('asyncopation_')}")
        else:
            lines.append(_SHORT.get(str(sql), statement.kind if sql is None else sql))
    return lines


@dataclass
class Bench:
    """A started ``RollbackDriver`` and the driver behind it."""

    real: GatedDriver
    front: RollbackDriver
    started: int

    def since_start(self) -> list[str]:
        return log(self.real)[self.started :]

    async def statement(self, sql: str = "stmt", kind: str = "execute") -> Any:
        async with self.front.connection() as connection:
            return await getattr(connection, kind)(sql, None)


@asynccontextmanager
async def bench(vendor: str, limit: float | None = 0.2) -> AsyncGenerator[Bench]:
    real = await opened_gated_driver()
    real.disconnect_errors = (LostConnection,)
    front = RollbackDriver("default", real, TRAITS[ENGINES[vendor]], limit)
    await front.start()
    found = Bench(real, front, len(real.statements))
    try:
        yield found
    finally:
        if not front.turns.closed:
            await front.stop(asyncio.current_task())
        await real.close()


# -- what reaches the connection ---------------------------------------------------------------
async def statement(b: Bench) -> None:
    await b.statement()


async def failing_statement(b: Bench) -> None:
    b.real.queue(ValueError("refused"))
    with suppress(ValueError):
        await b.statement()


async def failing_array(b: Bench) -> None:
    b.real.queue(ValueError("refused"))
    with suppress(ValueError):
        async with b.front.connection() as connection:
            await connection.execute_many("stmt", [(1,)])


async def block_that_commits(b: Bench) -> None:
    async with b.front.connection() as connection:
        await connection.begin()
        await connection.execute("stmt", None)
        await connection.commit()


async def block_that_rolls_back(b: Bench) -> None:
    async with b.front.connection() as connection:
        await connection.begin()
        await connection.execute("stmt", None)
        await connection.rollback()


async def block_that_is_left_open(b: Bench) -> None:
    async with b.front.connection() as connection:
        await connection.begin()


async def failing_statement_in_a_block(b: Bench) -> None:
    async with b.front.connection() as connection:
        await connection.begin()
        b.real.queue(ValueError("refused"))
        with suppress(ValueError):
            await connection.execute("stmt", None)
        await connection.rollback()


async def nested_block(b: Bench) -> None:
    async with b.front.connection() as connection:
        await connection.begin()
        await connection.savepoint("s_x1")
        await connection.release_savepoint("s_x1")
        await connection.commit()


async def commit_without_a_block(b: Bench) -> None:
    async with b.front.connection() as connection:
        await connection.commit()
        await connection.rollback()


STEPS: dict[str, Callable[[Bench], Awaitable[None]]] = {
    "statement": statement,
    "failing statement": failing_statement,
    "failing array": failing_array,
    "commit": block_that_commits,
    "rollback": block_that_rolls_back,
    "left open": block_that_is_left_open,
    "failure in a block": failing_statement_in_a_block,
    "nested": nested_block,
    "no block": commit_without_a_block,
}


async def log_of(vendor: str, step: str) -> list[str]:
    async with bench(vendor) as b:
        await STEPS[step](b)
        return b.since_start()


async def log_of_the_frame(vendor: str) -> list[str]:
    """What ``start()`` and ``stop()`` send."""
    async with bench(vendor) as b:
        await b.front.stop(asyncio.current_task())
        return log(b.real)


async def commit_with_a_violated_constraint(vendor: str) -> tuple[BaseException | None, list[str]]:
    """The constraint is violated when the end of the block has it checked."""
    violated = ValueError("violated")
    async with bench(vendor) as b:

        async def run() -> None:
            async with b.front.connection() as connection:
                await connection.begin()
                b.real.queue(violated)
                await connection.commit()

        return await raised_by(run()), b.since_start()


# -- losing the transaction -----------------------------------------------------------------------
@dataclass(frozen=True)
class Loss:
    first: BaseException | None
    """What the call raised that lost the transaction."""
    is_disconnect: bool
    later: BaseException | None
    """What a later statement raises."""
    sent_later: list[str]
    problem: Exception | None
    """What ``stop()`` has to tell."""


async def _cancelled_statement(b: Bench) -> BaseException | None:
    hold = b.real.hold_statements()
    task = asyncio.create_task(raised_by(b.statement()))
    await hold.wait_entered()
    task.cancel()
    return await task


async def _lost_connection(b: Bench) -> BaseException | None:
    b.real.queue(LostConnection("gone"))
    return await raised_by(b.statement())


async def _unknown_savepoint_at_the_end_of_a_block(b: Bench) -> BaseException | None:
    async def run() -> None:
        async with b.front.connection() as connection:
            await connection.begin()
            b.real.fail_next("release_savepoint", ValueError("no such savepoint"))
            await connection.commit()

    return await raised_by(run())


async def _lost_at_the_end_of_a_block(b: Bench) -> BaseException | None:
    async def run() -> None:
        async with b.front.connection() as connection:
            await connection.begin()
            b.real.fail_next("release_savepoint", LostConnection("gone"))
            await connection.commit()

    return await raised_by(run())


async def _lost_after_a_failure(b: Bench) -> BaseException | None:
    b.real.fail_next("release_savepoint", LostConnection("gone"))
    b.real.queue(ValueError("refused"))
    return await raised_by(b.statement())


async def _unknown_savepoint_after_a_failure(b: Bench) -> BaseException | None:
    b.real.fail_next("release_savepoint", ValueError("no such savepoint"))
    b.real.queue(ValueError("deadlock"))
    return await raised_by(b.statement())


async def _cancelled_in(b: Bench, kind: str, *, end: str | None) -> BaseException | None:
    """Cancelled in the first ``kind`` of a block that begins, or of its ``end``."""

    async def run() -> None:
        async with b.front.connection() as connection:
            await connection.begin()
            if end is not None:
                reached.set()
                await go_on.wait()
                await getattr(connection, end)()

    reached, go_on = asyncio.Event(), asyncio.Event()
    if end is None:
        hold = b.real.hold_controls()
        task = asyncio.create_task(raised_by(run()))
    else:
        task = asyncio.create_task(raised_by(run()))
        await reached.wait()
        hold = b.real.hold_controls()
        go_on.set()
    await hold.wait_entered()
    assert b.real.control_calls[-1] == kind
    task.cancel()
    error = await task
    b.real.control_hold = None
    return error


async def _cancelled_while_it_asks(b: Bench) -> BaseException | None:
    """After a failed statement, when the driver asks whether the transaction is still there."""
    b.real.queue(ValueError("refused"))
    hold = b.real.hold_controls()
    task = asyncio.create_task(raised_by(b.statement()))
    await hold.wait_entered()
    task.cancel()
    error = await task
    b.real.control_hold = None
    return error


async def _cancelled_behind_a_savepoint(b: Bench) -> BaseException | None:
    """When the driver sets its newest savepoint, after one of ``async_atomic``."""

    async def run() -> None:
        async with b.front.connection() as connection:
            await connection.begin()
            await connection.savepoint("s_x1")

    sent = 0

    async def second_savepoint() -> None:
        nonlocal sent
        sent += b.real.control_calls[-1] == "savepoint"
        if sent == 4:  # t1, t, s_x1, t
            reached.set()
            await asyncio.Event().wait()

    reached = asyncio.Event()
    b.real.control_during = second_savepoint
    task = asyncio.create_task(raised_by(run()))
    await reached.wait()
    task.cancel()
    error = await task
    b.real.control_during = None
    return error


LOSSES: dict[str, tuple[str, Callable[[Bench], Awaitable[BaseException | None]]]] = {
    "cancelled": ("postgresql", _cancelled_statement),
    "disconnected": ("oracle", _lost_connection),
    "end of a block": ("mysql", _unknown_savepoint_at_the_end_of_a_block),
    "lost at the end of a block": ("mysql", _lost_at_the_end_of_a_block),
    "lost after a failure": ("mysql", _lost_after_a_failure),
    "asked after a failure": ("mysql", _unknown_savepoint_after_a_failure),
    "cancelled BEGIN": ("oracle", partial(_cancelled_in, kind="savepoint", end=None)),
    "cancelled COMMIT": ("oracle", partial(_cancelled_in, kind="release_savepoint", end="commit")),
    "cancelled ROLLBACK": (
        "oracle",
        partial(_cancelled_in, kind="rollback_to_savepoint", end="rollback"),
    ),
    "cancelled while it asks": ("mysql", _cancelled_while_it_asks),
    "cancelled behind a savepoint": ("mysql", _cancelled_behind_a_savepoint),
}


async def lose(how: str) -> Loss:
    vendor, step = LOSSES[how]
    async with bench(vendor) as b:
        first = await step(b)
        b.real.hold = None
        before = len(b.real.statements)
        later = await raised_by(b.statement("later"))
        sent = log(b.real)[before:]
        is_disconnect = first is not None and b.front.is_disconnect(first)
        problem = await b.front.stop(asyncio.current_task())
        return Loss(first, is_disconnect, later, sent, problem)


async def unknown_start_at_the_end() -> Exception | None:
    """Something committed, and nothing noticed it before ``stop()``."""
    async with bench("oracle") as b:
        b.real.fail_next("rollback_to_savepoint", ValueError("no such savepoint"))
        return await b.front.stop(asyncio.current_task())


# -- who has the connection --------------------------------------------------------------------------
async def order_of_waiters() -> list[int]:
    """Five tasks ask while the connection is in use."""
    order: list[int] = []

    async def one(number: int) -> None:
        async with b.front.connection() as connection:
            await connection.execute("stmt", None)
            order.append(number)

    async with bench("mysql") as b:
        async with b.front.connection():
            waiting = [asyncio.create_task(one(number)) for number in range(5)]
            await yield_to_the_loop()
            assert len(b.front.turns.names()) == 6
        await asyncio.gather(*waiting)
    return order


async def long_queue(borrowers: int, each: float, limit: float) -> list[BaseException | None]:
    """Every borrower keeps the connection for less than the limit, all of them together for longer."""

    async def one() -> None:
        async with b.front.connection():
            await asyncio.sleep(each)

    async with bench("mysql", limit) as b:
        return await asyncio.gather(*(raised_by(one()) for _ in range(borrowers)))


async def block_that_waits_for_another_task() -> tuple[BaseException | None, str]:
    """The error of the other task, and the name of the one that holds the connection."""
    async with bench("mysql", 0.05) as b, b.front.connection() as connection:
        await connection.begin()
        waiter = asyncio.create_task(b.statement(), context=contextvars.Context())
        error = (await asyncio.gather(waiter, return_exceptions=True))[0]
        await connection.rollback()
        task = asyncio.current_task()
        assert task is not None
        return error, task.get_name()


async def second_borrow_of_the_holder() -> list[str]:
    async with bench("mysql") as b:
        async with b.front.connection():
            await b.statement("inner")
            other = asyncio.create_task(b.statement("other"))
            await yield_to_the_loop()
            before = list(b.since_start())
        await other
        return before


async def cancelled_waiters() -> tuple[list[str], Exception | None]:
    """One is cancelled while it waits, one when it has just been given the connection: the third gets it."""
    async with bench("mysql") as b:
        async with b.front.connection():
            waiting = asyncio.create_task(b.statement("waiting"))
            given = asyncio.create_task(b.statement("given"))
            third = asyncio.create_task(b.statement("third"))
            await yield_to_the_loop()
            waiting.cancel()
            await yield_to_the_loop()
        given.cancel()  # its turn has come, and it has not run yet
        await asyncio.gather(waiting, given, return_exceptions=True)
        await third
        sent = b.since_start()
        return sent, await b.front.stop(asyncio.current_task())


async def stream_outside_a_block() -> tuple[list[Any], list[str]]:
    """The body runs a query in another task."""
    async with bench("mysql") as b:
        b.real.queue([(1,), (2,), (3,)])
        chunks = []
        async with (
            b.front.connection() as connection,
            connection.stream("rows", None, 2) as stream,
        ):
            async for chunk in stream:
                chunks.append(chunk)
                await asyncio.create_task(b.statement("body"))
        return chunks, b.since_start()


async def errors_that_win_over_a_loss() -> tuple[
    list[BaseException | None], list[BaseException | None]
]:
    """The transaction is lost while the driver cleans up after an error: what the caller gets, and what leaving names
    as the reason."""
    refused, body, violated = ValueError("refused"), ValueError("body"), ValueError("violated")
    unknown = ValueError("no such savepoint")

    async def failing_body(b: Bench) -> None:
        async with b.front.connection() as connection:
            await connection.begin()
            raise body

    async def failing_commit(b: Bench) -> None:
        async with b.front.connection() as connection:
            await connection.begin()
            b.real.queue(violated)
            await connection.commit()

    errors, reasons = [], []
    for step in (Bench.statement, failing_body, failing_commit):
        async with bench("postgresql") as b:
            if step is Bench.statement:
                b.real.queue(refused)
            b.real.fail_next("rollback_to_savepoint", unknown)
            errors.append(await raised_by(step(b)))
            problem = await b.front.stop(asyncio.current_task())
            assert problem is not None
            reasons.append(problem.__cause__)
    return errors, reasons


async def second_borrow_inside_a_block() -> BaseException | None:
    """A task asks for a connection of the pool inside its own block. It would wait for itself."""
    async with bench("mysql", 0.05) as b, b.front.connection() as connection:
        await connection.begin()
        error = await raised_by(b.statement())
        await connection.rollback()
        return error


async def stream_inside_a_block() -> list[str]:
    """Another task asks while the stream is open, and after it: what was sent before the block ended."""
    async with bench("mysql") as b:
        async with b.front.connection() as connection:
            await connection.begin()
            async with connection.stream("rows", None, 1):
                other = asyncio.create_task(b.statement("other"))
                await yield_to_the_loop()
            await connection.execute("stmt", None)
            await yield_to_the_loop()
            sent = b.since_start()
            await connection.commit()
        await other
        return sent


async def end_of_a_stream_whose_connection_was_given_back() -> tuple[
    BaseException | None, list[str]
]:
    """Another task has the connection when the borrower of the stream ends: it keeps it. And what the borrower gets
    that goes on with its own connection."""
    async with bench("mysql") as b:
        go_on, begun = asyncio.Event(), asyncio.Event()

        async def block() -> None:
            async with b.front.connection() as connection:
                await connection.begin()
                begun.set()
                await go_on.wait()
                await connection.execute("in the block", None)
                await connection.commit()

        async with b.front.connection() as connection, connection.stream("rows", None, 1):
            other = asyncio.create_task(block())
            await begun.wait()
            error = await raised_by(connection.execute("stmt", None))
        third = asyncio.create_task(b.statement("third"))
        await yield_to_the_loop()
        go_on.set()
        await asyncio.gather(other, third)
        return error, [sql for sql in b.since_start() if " " not in sql or sql == "in the block"]


async def rollback_that_fails_at_the_end() -> tuple[Exception | None, list[bool]]:
    async with bench("postgresql") as b:
        b.real.fail_next("rollback", LostConnection("gone"))
        return await b.front.stop(asyncio.current_task()), b.real.released


async def statement_beside_a_pause() -> tuple[bool, list[str], list[str]]:
    """Whether ``pause()`` waited for the statement that ran, and what was sent before and after ``resume()``."""
    async with bench("postgresql") as b:
        hold = b.real.hold_sql("slow")
        slow = asyncio.create_task(b.statement("slow"))
        await hold.wait_entered()
        pausing = asyncio.create_task(b.front.pause())
        await yield_to_the_loop()
        waited = not pausing.done()
        hold.release()
        await pausing
        await slow
        following = asyncio.create_task(b.statement("next"))
        await yield_to_the_loop()
        paused = b.since_start()
        b.front.resume()
        await following
        return waited, paused, b.since_start()


async def cancelled_while_the_test_ends(call: str, *args: Any) -> tuple[BaseException | None, Any]:
    """What a borrower raised that was cancelled inside ``call``, and what leaving has to tell."""
    async with bench("mysql") as b:
        b.front.test_ended()
        await b.front.pause()
        b.front.resume()

        async def run() -> None:
            nonlocal hold
            async with b.front.connection() as connection:
                if call != "begin":
                    await connection.begin()
                hold = b.real.hold_controls()
                ready.set()
                await getattr(connection, call)(*args)

        hold, ready = b.real.hold_controls(), asyncio.Event()
        hold.release()
        task = asyncio.create_task(raised_by(run()))
        await ready.wait()
        await hold.wait_entered()
        task.cancel()
        await yield_to_the_loop()
        hold.release()
        return await task, await b.front.stop(asyncio.current_task())


async def second_cancel_while_starting() -> tuple[BaseException | None, list[str]]:
    """The first one comes in the first savepoint, the second while the connection goes back to the pool: the error, and
    how the return ended."""
    real = await opened_gated_driver()
    returned: list[str] = []
    returning, go_on = asyncio.Event(), asyncio.Event()
    borrow = real.connection

    @asynccontextmanager
    async def slow_to_return() -> AsyncGenerator[Any]:
        async with borrow() as connection:
            try:
                yield connection
            finally:
                returning.set()
                await go_on.wait()
                returned.append("to its end")

    real.connection = slow_to_return
    hold = real.hold_controls()
    front = RollbackDriver("default", real, TRAITS[ENGINES["mysql"]], 0.2)
    task = asyncio.create_task(raised_by(front.start()))
    await hold.wait_entered()
    task.cancel()
    await returning.wait()
    task.cancel()
    await yield_to_the_loop()
    go_on.set()
    return await task, returned


async def stalled_server_at_the_end(monkeypatch: Any) -> tuple[Exception | None, list[bool]]:
    """It answers no rollback."""
    monkeypatch.setattr(rollback_driver, "ROLLBACK_LIMIT", 0.05)
    async with bench("mysql") as b:
        b.real.hold_controls()
        async with asyncio.timeout(5):
            return await b.front.stop(asyncio.current_task()), b.real.released


async def connection_lost_at_the_end(kind: str) -> tuple[Exception | None, list[bool]]:
    """In one of the last calls."""
    async with bench("mysql") as b:
        b.real.fail_next(kind, LostConnection("gone"))
        return await b.front.stop(asyncio.current_task()), b.real.released


async def statement_that_ends_late() -> tuple[Exception | None, list[str]]:
    """A cancelled statement needs longer to end than the limit of the test: what is told, and what was sent before it
    had ended."""
    async with bench("mysql", 0.05) as b:
        begun, ended = asyncio.Event(), asyncio.Event()
        before, sent = 0, list[str]()

        async def slow_to_end() -> None:
            begun.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0.2)
                sent.extend(b.real.control_calls[before:])
                ended.set()

        b.real.during = slow_to_end
        task = asyncio.create_task(raised_by(b.statement()))
        await begun.wait()
        before = len(b.real.control_calls)
        problem = await b.front.stop(asyncio.current_task())
        assert ended.is_set()
        await task
        return problem, sent


async def another_statement_after_the_cancel() -> tuple[BaseException | None, list[str]]:
    """The borrower catches the cancel of its statement, and sends one more: its error, and what was sent."""
    errors: list[BaseException | None] = []

    async def borrower() -> None:
        async with b.front.connection() as connection:
            with suppress(asyncio.CancelledError):
                await connection.execute("slow", None)
            errors.append(await raised_by(connection.execute("another", None)))

    async with bench("mysql", 0.05) as b:
        hold = b.real.hold_sql("slow")
        task = asyncio.create_task(borrower())
        await hold.wait_entered()
        await b.front.stop(asyncio.current_task())
        await task
        return errors[0], b.since_start()


async def statement_that_never_ends(monkeypatch: Any) -> tuple[Exception | None, list[str], int]:
    """The problem that is told, what was sent on the connection, and how many were thrown away."""
    monkeypatch.setattr(rollback_driver, "ROLLBACK_LIMIT", 0.05)
    async with bench("mysql", 0.05) as b:
        begun, go_on = asyncio.Event(), asyncio.Event()

        async def ignores_the_cancel() -> None:
            begun.set()
            while not go_on.is_set():
                with suppress(asyncio.CancelledError):
                    await go_on.wait()

        b.real.during = ignores_the_cancel
        task = asyncio.create_task(raised_by(b.statement()))
        await begun.wait()
        before = len(b.real.control_calls)
        problem = await b.front.stop(asyncio.current_task())
        sent = b.real.control_calls[before:]
        go_on.set()
        await task
        return problem, sent, b.real.discarded


async def discarded_by_a_borrower() -> tuple[int, BaseException | None, Exception | None]:
    async with bench("mysql", 0.05) as b:
        async with b.front.connection() as returned:
            pass
        await returned.discard()  # another borrower may have the connection
        assert b.real.discarded == 0
        async with b.front.connection() as connection:
            await connection.discard()
        later = await raised_by(b.statement())
        return b.real.discarded, later, await b.front.stop(asyncio.current_task())


async def not_returned(*, lost: bool, left: bool) -> Exception | None:
    """The pool does not take the connection back. The transaction may be gone too, and a task may wait for it."""
    async with bench("mysql", 0.05) as b:
        assert b.front._manager is not None
        returned = b.front._manager.__aexit__

        async def refuse(*args: Any) -> None:
            await returned(*args)
            raise ValueError("not taken back")

        b.front._manager = cast("Any", SimpleNamespace(__aexit__=refuse))
        if lost:
            b.real.fail_next("rollback_to_savepoint", ValueError("no such savepoint"))
        if not left:
            return await b.front.stop(asyncio.current_task())
        async with b.front.connection() as connection:
            await connection.begin()
            waiter = asyncio.create_task(raised_by(b.statement()), name="the waiter")
            await yield_to_the_loop()
            problem = await b.front.stop(asyncio.current_task())
        await waiter
        return problem


async def interceptor_that_queries_at_the_end() -> BaseException | None:
    """The borrower asks a second time, for a query of its own, when leaving has begun."""
    async with bench("mysql") as b:
        ready = asyncio.Event()

        async def run() -> None:
            async with b.front.connection():
                ready.set()
                await go_on.wait()
                await b.statement("second")

        go_on = asyncio.Event()
        task = asyncio.create_task(raised_by(run()))
        await ready.wait()
        stopping = asyncio.create_task(b.front.stop(asyncio.current_task()))
        await yield_to_the_loop()
        go_on.set()
        error = await task
        await stopping
        return error


async def use_after_the_end() -> list[BaseException | None]:
    async with bench("mysql") as b:
        async with b.front.connection() as connection:
            stream = connection._chunks([(1,)], 1)
        return [
            await raised_by(connection.execute("stmt", None)),
            await raised_by(connection.begin()),
            await raised_by(anext(stream)),
        ]


# -- leaving -------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Leaving:
    problem: Exception | None
    borrower: BaseException | None
    """What the task got that held the connection."""
    waiter: BaseException | None
    late: BaseException | None
    """What a borrower gets that comes when the driver was left."""
    released: list[bool]
    ended_first: bool
    """The borrower ended before ``stop()`` did."""
    kept: BaseException | None
    """What the next statement of a borrower raises that went on."""


async def leave_with_a_borrower(
    *, ends: bool, stubborn: bool = False, limit: float | None = 0.05
) -> Leaving:
    release, go_on = asyncio.Event(), asyncio.Event()
    kept: list[BaseException | None] = [None]

    async def borrower() -> None:
        async with b.front.connection() as connection:
            await connection.begin()
            try:
                await release.wait()
            except asyncio.CancelledError:
                if not stubborn:
                    raise
                await go_on.wait()
                kept[0] = await raised_by(connection.execute("too late", None))

    async with bench("mysql", limit) as b:
        holder = asyncio.create_task(borrower(), name="the borrower")
        await yield_to_the_loop()
        waiter = asyncio.create_task(b.statement())
        await yield_to_the_loop()
        if ends:
            asyncio.get_running_loop().call_later(0.01, release.set)
        problem = await b.front.stop(asyncio.current_task())
        ended_first = holder.done()
        go_on.set()
        late = await raised_by(b.statement())
        errors = await asyncio.gather(holder, waiter, return_exceptions=True)
        released = b.real.released
        return Leaving(problem, errors[0], errors[1], late, released, ended_first, kept[0])


async def leave_when_the_holder_ends_meanwhile() -> Exception | None:
    """Its block is in a generator that nobody finishes, so it never gives the connection back."""
    release = asyncio.Event()

    async def rows() -> AsyncGenerator[None]:
        async with b.front.connection() as connection:
            await connection.begin()
            yield

    async def hold() -> None:
        await anext(generator)
        await release.wait()

    async with bench("mysql", 0.05) as b:
        generator = rows()
        holder = asyncio.create_task(hold(), name="the holder")
        await yield_to_the_loop()
        asyncio.get_running_loop().call_later(0.01, release.set)
        problem = await b.front.stop(asyncio.current_task())
        await holder
        with suppress(Exception):
            await generator.aclose()
        return problem


async def leave_when_it_is_given_back_at_the_limit() -> Exception | None:
    """In the moment in which the wait runs out."""
    async with bench("mysql", 0.02) as b:
        idle, given = b.front.turns.idle, asyncio.Event()

        async def never() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                idle.set()

        async def hold() -> None:
            async with b.front.connection():
                await given.wait()

        holder = asyncio.create_task(hold(), name="the holder")
        await yield_to_the_loop()
        b.front.turns.idle = cast(
            "Any", SimpleNamespace(is_set=idle.is_set, wait=never, set=idle.set)
        )
        problem = await b.front.stop(asyncio.current_task())
        given.set()
        await asyncio.gather(holder, return_exceptions=True)
        return problem


async def leave_during_a_statement() -> Exception | None:
    """A task that the test did not await is inside a statement."""
    async with bench("mysql", 0.05) as b:
        hold = b.real.hold_statements()
        task = asyncio.create_task(raised_by(b.statement()), name="left running")
        await hold.wait_entered()
        problem = await b.front.stop(asyncio.current_task())
        await task
        return problem


async def leave_in_the_task_that_holds_it() -> tuple[Exception | None, float]:
    """The problem, and how long it took: nobody waits for itself."""
    loop = asyncio.get_running_loop()
    async with bench("mysql", 5) as b, b.front.connection() as connection:
        await connection.begin()
        begun = loop.time()
        problem = await b.front.stop(asyncio.current_task())
        return problem, loop.time() - begun


async def failed_start(kind: str) -> tuple[BaseException | None, list[bool]]:
    """The error, and whether the connection was returned."""
    real = await opened_gated_driver()
    real.fail_next(kind, ValueError("refused"))
    front = RollbackDriver("default", real, TRAITS[ENGINES["mysql"]], 0.2)
    return await raised_by(front.start()), real.released


class DescribedDriver(RecordingDriver):
    server_data = "what the server said"

    def pool_stats(self) -> PoolStats:
        return PoolStats(3, 2, 1)


async def passed_through() -> tuple[object, PoolStats]:
    real = DescribedDriver()
    await real.open()
    front = RollbackDriver("default", real, TRAITS[ENGINES["mysql"]], None)
    return front.server_data, front.pool_stats()


async def capabilities_in_front_of(**values: bool) -> Capabilities:
    """What the layers above are told of a driver that has ``values``."""
    known = Capabilities(server_version=(17, 0), atomic_execute_many=True, **values)
    real = RecordingDriver(known)
    await real.open()
    return RollbackDriver("default", real, TRAITS[ENGINES["mysql"]], None).capabilities


def notes_of(error: BaseException | None) -> list[str]:
    """Its notes, or those of its cause: a loss that the driver tells itself has the server's error as its cause."""
    assert error is not None
    return [*getattr(error, "__notes__", []), *getattr(error.__cause__, "__notes__", [])]

"""``RollbackDriver`` in front of a recording driver: what reaches the connection, and who waits for it."""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any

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


async def _unknown_savepoint_after_a_failure(b: Bench) -> BaseException | None:
    b.real.fail_next("release_savepoint", ValueError("no such savepoint"))
    b.real.queue(ValueError("deadlock"))
    return await raised_by(b.statement())


LOSSES: dict[str, tuple[str, Callable[[Bench], Awaitable[BaseException | None]]]] = {
    "cancelled": ("postgresql", _cancelled_statement),
    "disconnected": ("oracle", _lost_connection),
    "end of a block": ("mysql", _unknown_savepoint_at_the_end_of_a_block),
    "asked after a failure": ("mysql", _unknown_savepoint_after_a_failure),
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
    order: list[int] = []

    async def one(number: int) -> None:
        async with b.front.connection() as connection:
            await connection.execute("stmt", None)
            order.append(number)

    async with bench("mysql") as b:
        await asyncio.gather(*(one(number) for number in range(5)))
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


async def leave_with_a_borrower(*, ends: bool, stubborn: bool = False) -> Leaving:
    release = asyncio.Event()

    async def borrower() -> None:
        async with b.front.connection() as connection:
            await connection.begin()
            try:
                await release.wait()
            except asyncio.CancelledError:
                if not stubborn:
                    raise
                await asyncio.sleep(0.2)

    async with bench("mysql", 0.05) as b:
        holder = asyncio.create_task(borrower(), name="the borrower")
        await yield_to_the_loop()
        waiter = asyncio.create_task(b.statement())
        await yield_to_the_loop()
        if ends:
            asyncio.get_running_loop().call_later(0.01, release.set)
        problem = await b.front.stop(asyncio.current_task())
        late = await raised_by(b.statement())
        errors = await asyncio.gather(holder, waiter, return_exceptions=True)
        return Leaving(problem, errors[0], errors[1], late, b.real.released)

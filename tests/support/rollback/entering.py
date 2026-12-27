"""``rolled_back()`` over the fake drivers of ``ExecEnv``: entering, leaving, and what it refuses meanwhile."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import asyncopation
from asyncopation import async_atomic
from asyncopation.connection import registry
from asyncopation.connection.executor import current_executor
from asyncopation.testing import rolled_back
from tests.support.aio import yield_to_the_loop
from tests.support.executors.fakes import ExecEnv
from tests.support.executors.ops import raised_by


async def query(alias: str = "default", sql: str = "stmt") -> Any:
    return await current_executor(alias).fetch_all(sql, None)


def is_open(env: ExecEnv, alias: str = "default") -> bool:
    return env.drivers[alias].opened


async def in_three_tasks(env: ExecEnv) -> list[str]:
    """Entered in one task, used in a second and left in a third, as a fixture of pytest-asyncio is."""
    context = rolled_back()
    await asyncio.create_task(context.__aenter__())
    await asyncio.create_task(query())
    await asyncio.create_task(context.__aexit__(None, None, None))
    return env.default.kinds()


async def pool_after(env: ExecEnv, *, open_before: bool) -> bool:
    if open_before:
        await asyncopation.setup(["default"])
    async with rolled_back():
        await query()
    return is_open(env)


async def _nested() -> None:
    async with rolled_back(), rolled_back():
        pass


async def _entered_twice() -> None:
    context = rolled_back()
    async with context:
        pass
    async with context:
        pass


async def _in_a_block() -> None:
    async with async_atomic(), rolled_back():
        pass


async def _with_a_statement_under_way() -> None:
    registry.statement_started("default")
    try:
        async with rolled_back():
            pass
    finally:
        registry.statement_finished("default")


async def _other_alias() -> None:
    async with rolled_back():
        await query("other")


async def _other_loop() -> None:
    async with rolled_back():
        await asyncio.to_thread(asyncio.run, query())


async def _setup_in_another_loop() -> None:
    async with rolled_back():
        await asyncio.to_thread(asyncio.run, asyncopation.setup(["default"]))


REFUSED: dict[str, Callable[[], Awaitable[None]]] = {
    "nested": _nested,
    "entered twice": _entered_twice,
    "in a block": _in_a_block,
    "a statement is under way": _with_a_statement_under_way,
    "another alias": _other_alias,
    "another loop": _other_loop,
    "setup() in another loop": _setup_in_another_loop,
}


async def refused(what: str) -> tuple[BaseException | None, bool]:
    """The error, and whether something is still rolled back after it."""
    error = await raised_by(REFUSED[what]())
    return error, bool(registry.rolled_back)


async def pool_of_another_alias(env: ExecEnv) -> tuple[bool, bool]:
    """``setup()`` opens every alias, as the lifespan of an application does; ``close()`` closes only what is not
    rolled back."""
    async with rolled_back():
        await asyncopation.setup()
        opened = is_open(env, "other")
        await asyncopation.close()
        return opened, is_open(env, "other")


async def two_aliases_of_which_one_fails(env: ExecEnv) -> tuple[BaseException | None, list[str]]:
    failure = ValueError("no transaction")
    env.other.fail_next("begin", failure)

    async def run() -> None:
        async with rolled_back("default", "other"):
            pass

    error = await raised_by(run())
    return error, [*env.default.kinds(), *(name for name in env.drivers if is_open(env, name))]


async def close_and_go_on(env: ExecEnv) -> list[str]:
    """A shutdown in the middle of the test, and a query and a second start after it."""
    async with rolled_back():
        await query(sql="before")
        await asyncopation.close()
        await query(sql="after close")
        await asyncopation.setup()
        await query(sql="after setup")
    return [str(s.sql or s.kind) for s in env.default.statements]


async def close_refuses_while_it_waits(env: ExecEnv) -> tuple[BaseException | None, bool]:
    """Whether a new query is refused while ``close()`` waits for one, and whether the pool is still open."""
    hold = env.default.hold_sql("slow")
    async with rolled_back():
        slow = asyncio.create_task(query(sql="slow"))
        await hold.wait_entered()
        closing = asyncio.create_task(asyncopation.close())
        await yield_to_the_loop()
        error = await raised_by(query())
        hold.release()
        await asyncio.gather(slow, closing)
        return error, is_open(env)


async def close_while_entering(env: ExecEnv) -> tuple[BaseException | None, bool]:
    await asyncopation.setup(["default"])
    hold = env.default.hold_controls()

    async def enter() -> None:
        async with rolled_back():
            pass

    entering = asyncio.create_task(raised_by(enter()))
    await hold.wait_entered()
    await asyncopation.close()
    hold.release()
    return await entering, bool(registry.rolled_back)


async def leaving_is_cancelled(env: ExecEnv) -> tuple[BaseException | None, str, bool]:
    """The outcome, the last call of the connection, and whether the alias is free again."""
    await asyncopation.setup(["default"])
    context = rolled_back()
    await context.__aenter__()
    hold = env.default.hold_controls()
    leaving = asyncio.create_task(raised_by(context.__aexit__(None, None, None)))
    await hold.wait_entered()
    leaving.cancel()
    await yield_to_the_loop()
    leaving.cancel()
    await yield_to_the_loop()
    hold.release()
    return await leaving, env.default.kinds()[-1], bool(registry.rolled_back)


async def failing_test_with_a_loss(env: ExecEnv) -> BaseException | None:
    """The transaction is lost, and then the test fails for a reason of its own."""

    async def run() -> None:
        async with rolled_back():
            env.default.fail_next("rollback_to_savepoint", ValueError("no such savepoint"))
            raise AssertionError("1 != 2")

    return await raised_by(run())


async def query_after_the_loop_was_closed() -> Any:
    """A loop that was closed without leaving ``rolled_back()`` does not count any more."""
    loop = asyncio.new_event_loop()

    def enter() -> None:
        loop.run_until_complete(rolled_back("other").__aenter__())
        loop.close()

    await asyncio.to_thread(enter)
    found = await query(), registry.is_rolled_back("other")
    registry.purge_closed_loops()
    registry.take_leaked()
    return found

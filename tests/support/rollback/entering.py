"""``rolled_back()`` over the fake drivers of ``ExecEnv``: entering, leaving, and what it refuses meanwhile."""

from __future__ import annotations

import asyncio
import contextvars
import gc
import threading
import weakref
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing, suppress
from dataclasses import dataclass
from typing import Any, Literal

import asyncopation
from asyncopation import async_atomic
from asyncopation.connection import django_guard, executor, registry
from asyncopation.connection.executor import current_executor
from asyncopation.connection.lifecycle import ensure_driver
from asyncopation.testing import rolled_back
from asyncopation.testing.rollback_driver import RollbackDriver
from tests.support.aio import yield_to_the_loop
from tests.support.executors.context_writers import make_writer, write_back
from tests.support.executors.fakes import ExecEnv
from tests.support.executors.ops import raised_by
from tests.support.executors.owner_pins import DEFAULT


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


async def _with_a_block_on_another_alias() -> None:
    """It has its connection already, and would commit in the test."""
    async with async_atomic(using="other"):

        async def enter() -> None:
            async with rolled_back():
                pass

        await asyncio.create_task(enter(), context=contextvars.Context())


def _enter_beside_a_statement_of_another_loop() -> None:
    loop = asyncio.new_event_loop()

    async def begin() -> None:
        registry.statement_started("default")

    async def enter() -> None:
        async with rolled_back():
            pass

    try:
        loop.run_until_complete(begin())
        asyncio.run(enter())
    finally:
        loop.close()
        registry.purge_closed_loops()


async def _with_a_statement_in_another_loop() -> None:
    await asyncio.to_thread(_enter_beside_a_statement_of_another_loop)


async def _other_alias() -> None:
    async with rolled_back():
        await query("other")


async def _other_loop() -> None:
    async with rolled_back():
        await asyncio.to_thread(asyncio.run, query())


async def _other_loop_with_a_pool() -> None:
    """Its pool was open before."""
    entered = asyncio.Event()
    opened, loop = asyncio.Event(), asyncio.get_running_loop()

    async def elsewhere() -> None:
        await asyncopation.setup(["default"])
        loop.call_soon_threadsafe(opened.set)
        try:
            await asyncio.to_thread(
                asyncio.run_coroutine_threadsafe(entered.wait(), loop).result, 10
            )
            await query()
        finally:
            await asyncopation.close()

    thread = asyncio.create_task(asyncio.to_thread(asyncio.run, elsewhere()))
    await opened.wait()
    async with rolled_back():
        entered.set()
        await thread


async def _other_alias_that_was_opening(env: ExecEnv) -> None:
    """Its query waited for the pool to open when the test began."""
    opening, go_on = asyncio.Event(), asyncio.Event()

    async def slow_open() -> None:
        opening.set()
        await go_on.wait()
        env.other.opened = True

    env.other.open = slow_open
    waiting = asyncio.create_task(query("other"))
    await opening.wait()
    queued = asyncio.create_task(raised_by(query("other")))
    await yield_to_the_loop()
    async with rolled_back():
        go_on.set()
        error = await raised_by(waiting)
        assert type(await queued) is type(error)
        assert env.other.statements == []
        if error is not None:
            raise error


async def _statement_that_starts_meanwhile(env: ExecEnv) -> None:
    """While the connection of the test is being prepared, a task gets another one of the pool."""
    await asyncopation.setup(["default"])
    hold, slow = env.default.hold_controls(), env.default.hold_sql("slow")

    async def enter() -> None:
        async with rolled_back():
            pass

    entering = asyncio.create_task(raised_by(enter()))
    await hold.wait_entered()
    running = asyncio.create_task(query(sql="slow"))
    await slow.wait_entered()
    hold.release()
    error = await entering
    slow.release()
    await running
    if error is not None:
        raise error


async def _other_alias_that_setup_was_opening(env: ExecEnv) -> None:
    """``setup()`` may open it; the query that waited for it may not go on."""
    opening, go_on = asyncio.Event(), asyncio.Event()
    original = env.other.open

    async def slow_open() -> None:
        opening.set()
        await go_on.wait()
        await original()

    env.other.open = slow_open
    setup = asyncio.create_task(asyncopation.setup(["other"]))
    await opening.wait()
    queued = asyncio.create_task(query("other"))
    await yield_to_the_loop()
    try:
        async with rolled_back():
            go_on.set()
            await setup
            await queued
    finally:
        await asyncopation.close()


WHILE_OPENING: dict[str, Callable[[ExecEnv], Awaitable[None]]] = {
    "query": _other_alias_that_was_opening,
    "setup()": _other_alias_that_setup_was_opening,
}


async def _setup_in_another_loop() -> None:
    async with rolled_back():
        await asyncio.to_thread(asyncio.run, asyncopation.setup(["default"]))


REFUSED: dict[str, Callable[[], Awaitable[None]]] = {
    "another loop with a pool": _other_loop_with_a_pool,
    "nested": _nested,
    "entered twice": _entered_twice,
    "in a block": _in_a_block,
    "a statement is under way": _with_a_statement_under_way,
    "a block on another alias": _with_a_block_on_another_alias,
    "a statement in another loop": _with_a_statement_in_another_loop,
    "another alias": _other_alias,
    "another loop": _other_loop,
    "setup() in another loop": _setup_in_another_loop,
}


async def refused(what: str) -> tuple[BaseException | None, bool]:
    """The error, and whether something is still rolled back after it."""
    error = await raised_by(REFUSED[what]())
    return error, bool(registry.rolled_back)


async def refused_while_it_was_opening(
    env: ExecEnv, opened_by: str
) -> tuple[BaseException | None, list[Any], bool]:
    """The error, what was sent to the other alias, and whether its pool is open."""
    error = await raised_by(WHILE_OPENING[opened_by](env))
    return error, env.other.statements, is_open(env, "other")


def _in_another_thread(
    work: Callable[[], Awaitable[Any]], alias: str
) -> list[BaseException | None]:
    """The outcome of ``work``, which got its driver before ``rolled_back()`` was entered in this thread."""
    allowed, entered = threading.Event(), threading.Event()
    outcome: list[BaseException | None] = []

    async def elsewhere() -> None:
        await ensure_driver(alias)
        allowed.set()
        assert entered.wait(5)
        outcome.append(await raised_by(work()))
        await asyncopation.close()

    thread = threading.Thread(target=lambda: asyncio.run(elsewhere()))
    thread.start()
    assert allowed.wait(5)

    async def enter() -> None:
        async with rolled_back():
            entered.set()
            await asyncio.to_thread(thread.join, 5)
        await asyncopation.close()

    try:
        asyncio.run(enter())
    finally:
        entered.set()
        thread.join(5)
    return outcome


async def counted_after_another_thread_entered(alias: str) -> tuple[BaseException | None, int]:
    """A statement of ``alias`` whose driver was given out before: its error, and how many are counted after it."""
    counted: list[int] = []

    async def start() -> None:
        try:
            registry.statement_started(alias)
        finally:
            counted.append(registry.in_flight(alias))

    outcome = await asyncio.to_thread(_in_another_thread, start, alias)
    return outcome[0], counted[0]


async def entered_in_another_loop_meanwhile(monkeypatch: Any) -> tuple[BaseException | None, int]:
    """Another thread enters between the last look and the exchange of the driver: the error of this one, and how often
    the alias is rolled back then."""
    put_in_front, loop, other = registry.put_in_front, asyncio.new_event_loop(), rolled_back()

    def in_a_thread(work: Awaitable[Any]) -> None:
        thread = threading.Thread(target=loop.run_until_complete, args=(work,))
        thread.start()
        thread.join()

    def enter_before(*args: Any) -> None:
        monkeypatch.setattr(registry, "put_in_front", put_in_front)
        in_a_thread(other.__aenter__())
        put_in_front(*args)

    monkeypatch.setattr(registry, "put_in_front", enter_before)

    async def enter() -> None:
        async with rolled_back():
            pass

    try:
        return await raised_by(enter()), len(registry.rolled_back)
    finally:
        in_a_thread(other.__aexit__(None, None, None))
        loop.close()


async def begun_in_another_thread_at_the_last_moment(
    monkeypatch: Any,
) -> tuple[BaseException | None, bool]:
    """It is counted between the last look and the exchange of the driver: the error of ``rolled_back()``, and whether
    something is still rolled back."""
    put_in_front, loop = registry.put_in_front, asyncio.new_event_loop()

    async def begin() -> None:
        registry.statement_started("other")

    def begin_before(*args: Any) -> None:
        thread = threading.Thread(target=lambda: loop.run_until_complete(begin()))
        thread.start()
        thread.join()
        put_in_front(*args)

    monkeypatch.setattr(registry, "put_in_front", begin_before)

    async def enter() -> None:
        async with rolled_back():
            pass

    try:
        return await raised_by(enter()), bool(registry.rolled_back)
    finally:
        loop.close()
        registry.purge_closed_loops()


async def statement_that_starts_meanwhile(env: ExecEnv) -> BaseException | None:
    return await raised_by(_statement_that_starts_meanwhile(env))


async def close_that_has_begun_while_entering(env: ExecEnv) -> BaseException | None:
    """``close()`` has not got to the pool yet when the connection of the test is ready."""
    await asyncopation.setup(["default", "other"])
    hold, closing, go_on = env.default.hold_controls(), asyncio.Event(), asyncio.Event()
    original = env.other.close

    async def slow_close() -> None:
        closing.set()
        await go_on.wait()
        await original()

    env.other.close = slow_close

    async def enter() -> None:
        async with rolled_back("default"):
            pass

    entering = asyncio.create_task(raised_by(enter()))
    await hold.wait_entered()
    key = ("default", asyncio.get_running_loop())
    registry._entries[key] = registry._entries.pop(key)  # closed last
    ending = asyncio.create_task(asyncopation.close())
    await closing.wait()
    hold.release()
    error = await entering
    go_on.set()
    await ending
    return error


async def setup_that_fails_after_the_test_began(
    env: ExecEnv,
) -> tuple[BaseException | None, int, bool]:
    """It had opened the pool that is rolled back by then: its error, how many connections the test used, and whether
    that pool is open after it."""
    opening, go_on = asyncio.Event(), asyncio.Event()

    async def refuse() -> None:
        opening.set()
        await go_on.wait()
        raise ValueError("no server")

    env.other.open = refuse
    setup = asyncio.create_task(raised_by(asyncopation.setup(["default", "other"])))
    await opening.wait()
    async with rolled_back():
        await query(sql="before")
        go_on.set()
        error = await setup
        await query(sql="after")
    return error, env.default.borrows, is_open(env)


async def failure_while_leaving_one_of_two(monkeypatch: Any) -> tuple[BaseException | None, bool]:
    """The error, and whether something is still rolled back."""
    stop = RollbackDriver.stop

    async def failing(self: RollbackDriver, leaver: Any) -> Exception | None:
        await stop(self, leaver)
        if self.alias == "other":  # left first
            raise ValueError("no way back")
        return None

    monkeypatch.setattr(RollbackDriver, "stop", failing)

    async def run() -> None:
        async with rolled_back("default", "other"):
            await query()

    return await raised_by(run()), bool(registry.rolled_back)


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
    assert env.default.released == env.other.released == [True]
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


async def close_that_runs_out_of_time(env: ExecEnv) -> tuple[BaseException | None, list[str]]:
    """In a test, with a statement under way: its error, and the pools that are still open."""
    hold = env.default.hold_sql("slow")
    async with rolled_back():
        await asyncopation.setup(["other"])
        slow = asyncio.create_task(query(sql="slow"))
        await hold.wait_entered()
        error = await raised_by(asyncopation.close(timeout=0.01))
        found = [name for name in env.drivers if is_open(env, name)]
        hold.release()
        await slow
        return error, found


async def block_that_close_did_not_wait_for(env: ExecEnv) -> tuple[BaseException | None, Any]:
    """In a test: what ``close()`` raised while the block was open, and what a query in it gives after that."""
    async with rolled_back(), async_atomic():
        await query(sql="before")
        error = await raised_by(asyncopation.close(timeout=0.01))
        return error, await raised_by(query(sql="after"))


async def block_that_gets_its_turn_while_close_goes_on(
    env: ExecEnv,
) -> tuple[Any, BaseException | None]:
    """``close()`` ran out of time in a test, and waits for the pool of another alias. A block of the test that waited
    for its turn begins meanwhile: what it raised, and what ``close()`` did."""
    may_close, is_closing, close_other = asyncio.Event(), asyncio.Event(), env.other.close

    async def slow_close(*args: Any, **kwargs: Any) -> None:
        is_closing.set()
        await may_close.wait()
        await close_other(*args, **kwargs)

    async def block() -> None:
        async with async_atomic():
            await query(sql="late")

    env.other.close = slow_close
    async with rolled_back():
        await asyncopation.setup()
        outside = contextvars.copy_context()  # of the block that is open first
        async with async_atomic():
            waiting = asyncio.create_task(raised_by(block()), context=outside)
            await yield_to_the_loop()
            closing = asyncio.create_task(raised_by(asyncopation.close(timeout=0.01)))
            await is_closing.wait()
        error = await waiting
        may_close.set()
        return error, await closing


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
    error = await entering
    assert env.default.released == [True]
    return error, bool(registry.rolled_back)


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


async def leaving_is_cancelled_after_a_loss(env: ExecEnv) -> BaseException | None:
    await asyncopation.setup(["default"])
    context = rolled_back()
    await context.__aenter__()
    env.default.fail_next("rollback_to_savepoint", ValueError("no such savepoint"))
    hold = env.default.hold_controls()
    leaving = asyncio.create_task(raised_by(context.__aexit__(None, None, None)))
    await hold.wait_entered()
    leaving.cancel()
    await yield_to_the_loop()
    hold.release()
    return await leaving


async def two_tasks_enter_at_once(env: ExecEnv) -> tuple[list[BaseException | None], bool]:
    """The first one opens the pool, and the second one is the faster to enter: what each raised, and whether the pool
    is open after both."""
    calls = 0
    first_begins, go_on = asyncio.Event(), asyncio.Event()

    async def first_waits() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            first_begins.set()
            await go_on.wait()

    async def enter() -> None:
        async with rolled_back():
            go_on.set()
            await first

    env.default.control_during = first_waits
    first = asyncio.create_task(raised_by(enter()))
    await first_begins.wait()
    second = await raised_by(enter())
    return [await first, second], is_open(env)


async def enter_beside_a_statement_that_is_rolled_back(env: ExecEnv) -> list[str]:
    """The aliases that are rolled back then."""
    hold = env.default.hold_sql("slow")
    async with rolled_back():
        slow = asyncio.create_task(query(sql="slow"))
        await hold.wait_entered()
        async with rolled_back("other"):
            found = sorted(alias for alias, _ in registry.rolled_back)
        hold.release()
        await slow
    return found


async def two_tasks_enter_side_by_side() -> list[str]:
    """Neither waits for the server, so both find the alias free when they ask."""
    contexts = [rolled_back(), rolled_back()]
    found = await asyncio.gather(
        *(context.__aenter__() for context in contexts), return_exceptions=True
    )
    front = registry.entry("default", asyncio.get_running_loop())
    assert front is not None
    behind = type(front.real).__name__
    await contexts[0].__aexit__(None, None, None)
    return [*(type(one).__name__ for one in found), behind]


async def limits() -> list[float | None]:
    """The limit of the driver by default, and as given."""
    found: list[float | None] = []
    for context in (rolled_back(), rolled_back(timeout=None), rolled_back(timeout=7)):
        async with context:
            held = registry.entry("default", asyncio.get_running_loop())
            assert held is not None
            found.append(held.driver.turns.timeout)  # ty: ignore[missing-attribute]
    return found


@dataclass(frozen=True)
class AfterAnAbandonedBlock:
    leaving: BaseException | None
    guarded: bool
    """Django's connection is still checked as inside a block."""
    of_the_generator: list[BaseException | None]
    """What a query and a block of the old generator raise inside the next test."""
    sent: list[str]
    """By the next test."""
    still_in_its_block: bool


async def block_in_a_generator_that_nobody_finishes(
    env: ExecEnv, *, same_task: bool
) -> AfterAnAbandonedBlock:
    """The test leaves it behind, and the next one, in the same task or in one that shares its Context, as those of a
    pytest plugin do, opens a block of its own."""

    async def block() -> None:
        async with async_atomic():
            await query(sql="of the old one")

    async def rows() -> AsyncGenerator[list[BaseException | None]]:
        async with async_atomic():
            yield []
            yield [await raised_by(query(sql="of the old one")), await raised_by(block())]

    generator = rows()

    async def abandon() -> None:
        async with rolled_back():
            await anext(generator)

    leaving = await raised_by(abandon())

    async def go_on() -> AfterAnAbandonedBlock:
        guarded = django_guard._in_a_transaction("default")
        before = len(env.default.statements)
        async with rolled_back():
            await asyncio.create_task(query(sql="outside a block"))
            async with async_atomic():
                of_the_generator = await anext(generator)
                await query(sql="first")
                with suppress(Exception):
                    await generator.aclose()
                await query(sql="second")
                still_in_its_block = current_executor("default").pinned
            sent = [str(s.sql) for s in env.default.statements[before:] if s.kind == "fetch_all"]
        return AfterAnAbandonedBlock(leaving, guarded, of_the_generator, sent, still_in_its_block)

    if same_task:
        return await go_on()
    task = asyncio.current_task()
    assert task is not None
    return await asyncio.create_task(go_on(), context=task.get_context())


@dataclass(frozen=True)
class AfterLeavingInsideABlock:
    errors: list[BaseException | None]
    """Of a query, of a block, and of a task with a query."""
    sent: list[str]
    later: Any
    """What a query after the block gives."""


async def after_a_block_that_nobody_left(
    *, in_a_generator: bool, left_elsewhere: bool
) -> tuple[Any, Any]:
    """What a query gives after ``rolled_back()``, and what one in the next, when the first was left with an open block
    of a task that is gone and shared this Context, in a generator or not. ``rolled_back()`` may be left in another
    one."""
    this = asyncio.current_task()
    assert this is not None
    await asyncopation.setup(["default"])

    async def rows() -> AsyncGenerator[None]:
        async with async_atomic():
            yield

    generator, block = rows(), async_atomic()

    async def enter() -> None:
        if in_a_generator:
            await anext(generator)
        else:
            await block.__aenter__()

    context = rolled_back()
    await context.__aenter__()
    await asyncio.create_task(enter(), context=this.get_context())
    leaving = raised_by(context.__aexit__(None, None, None))
    elsewhere = contextvars.copy_context() if left_elsewhere else this.get_context()
    await asyncio.create_task(leaving, context=elsewhere)
    after = None if left_elsewhere else await query()
    async with rolled_back():
        found = await query()
    with suppress(Exception):
        await generator.aclose()
    return after, found


async def left_inside_a_block(
    env: ExecEnv,
    *,
    in_a_generator: bool = False,
    context_is_lost: bool = False,
    an_older_block_is_back: bool = False,
) -> AfterLeavingInsideABlock:
    """``rolled_back()`` is left by code that is still in a block of its own, which may be the body of a generator. A
    task that shares the Context may have written an older copy of it back: the block is not in that."""

    async def block() -> None:
        async with async_atomic():
            await query(sql="late")

    errors: list[BaseException | None] = []
    sent: list[str] = []
    context = rolled_back()
    await context.__aenter__()
    this = asyncio.current_task()
    assert this is not None
    writer, written = make_writer("sync_to_async"), asyncio.Event()

    async def start_writing() -> asyncio.Task[None]:
        task = asyncio.create_task(write_back(writer, written), context=this.get_context())
        await writer.started.wait()
        return task

    async def lose_the_context() -> None:
        writer.release()
        await written.wait()
        assert (DEFAULT in executor._pinned.get()) is an_older_block_is_back

    async def leave_and_go_on() -> None:
        if context_is_lost:
            await lose_the_context()
        await raised_by(context.__aexit__(None, None, None))
        before = len(env.default.statements)
        if an_older_block_is_back:  # before the owner put the block back
            errors.append(await raised_by(asyncio.create_task(block())))
        if context_is_lost:  # a task that shares the Context, before the owner put the block back
            shared = this.get_context()
            errors.append(await raised_by(asyncio.create_task(block(), context=shared)))
        errors.append(await raised_by(block()))
        errors.append(await raised_by(query(sql="late")))
        errors.append(await raised_by(asyncio.create_task(query(sql="late"))))
        sent.extend(str(s.sql or s.kind) for s in env.default.statements[before:])

    async def rows() -> AsyncGenerator[None]:
        async with async_atomic():
            await leave_and_go_on()
            yield

    writing: asyncio.Task[None] | None = None
    if context_is_lost:
        async with async_atomic():
            if an_older_block_is_back:
                writing = await start_writing()
        # The copy has a mapping, without the block that is opened next.
        writing = writing or await start_writing()
    with suppress(Exception):
        if in_a_generator:
            async with aclosing(rows()) as generator:
                await anext(generator)
        else:
            async with async_atomic():
                await leave_and_go_on()
    if writing is not None:
        await writing
    return AfterLeavingInsideABlock(errors, sent, await query())


async def task_in_a_block_that_was_left(
    env: ExecEnv, *, after: Literal["signal", "query", "block"]
) -> BaseException | None:
    """The Context loses the block after ``rolled_back()`` was left in it. Then its task sends a signal
    (``pinned_snapshot()``), or tries a query or a block. What the query of a task raises that starts after this."""

    async def block() -> None:
        async with async_atomic():
            await query(sql="late")

    this = asyncio.current_task()
    assert this is not None
    context = rolled_back()
    await context.__aenter__()
    async with async_atomic():
        await query()  # the copy has a mapping, without the block that is opened next
    writer, written = make_writer("sync_to_async"), asyncio.Event()
    writing = asyncio.create_task(write_back(writer, written), context=this.get_context())
    await writer.started.wait()
    error: BaseException | None = None
    with suppress(Exception):
        async with async_atomic():
            await raised_by(context.__aexit__(None, None, None))
            writer.release()
            await writing
            match after:
                case "signal":
                    executor.pinned_snapshot()
                case "query":
                    await raised_by(query(sql="late"))
                case "block":
                    await raised_by(block())
            error = await raised_by(asyncio.create_task(query(sql="late")))
    return error


async def cancelled_when_the_pool_was_just_open(
    env: ExecEnv, *, later: bool
) -> tuple[BaseException | None, bool]:
    """The cancel comes in the step of the loop in which ``open()`` returns, or in the next one: the error, and whether
    the pool is open."""
    opened = env.default.open

    async def open_and_cancel() -> None:
        await opened()
        if later:
            asyncio.get_running_loop().call_soon(entering.cancel)
        else:
            entering.cancel()

    env.default.open = open_and_cancel
    entering = asyncio.create_task(raised_by(ensure_driver("default")))
    return await entering, env.default.opened


async def half_read_stream(env: ExecEnv) -> tuple[BaseException | None, Any, float]:
    """A failed test keeps a stream alive that it did not read to its end, by its traceback: its error, what the next
    test on the same loop reads, and how long ``close()`` takes after it."""
    env.default.results_by_sql["rows"] = [(1,), (2,)]
    await asyncopation.setup(["default"])

    async def rows() -> AsyncGenerator[Any]:
        async with current_executor("default").stream("rows", None, 1) as chunks:
            async for chunk in chunks:
                yield chunk

    async def failing() -> None:
        async with rolled_back():
            stream = rows()
            assert await anext(stream) == "something else"

    error = await raised_by(failing())
    async with rolled_back():
        found = await query()
    loop = asyncio.get_running_loop()
    begun = loop.time()
    await asyncopation.close()
    return error, found, loop.time() - begun


def _statement() -> Callable[[], None]:
    started = registry.statement_started("default")
    return lambda: registry.statement_finished("default", started)


STARTED: dict[str, Callable[[], Callable[[], None]]] = {
    "statement": _statement,
    "unit of a pin": lambda: executor._Unit("default").finish,
}


async def late_end(what: str) -> int:
    """How many are in flight when one that began in a test ends beside one that began after it."""
    async with rolled_back():
        finish = STARTED[what]()
    finish_the_new_one = _statement()
    finish()
    found = registry.in_flight("default")
    finish_the_new_one()
    return found


async def close_that_waits_for_the_test(env: ExecEnv) -> bool:
    """``close()`` waits for something that began in the test, which ends without it: whether ``close()`` goes on."""
    async with rolled_back():
        registry.statement_started("default")
        closing = asyncio.create_task(asyncopation.close())
        await yield_to_the_loop()
    done, _ = await asyncio.wait({closing}, timeout=2)
    return bool(done)


async def failing_setup_of_another_alias(env: ExecEnv) -> tuple[BaseException | None, list[str]]:
    """It closes what it opened, and not the pool that is rolled back: its error, and what was sent before and after."""

    async def refuse() -> None:
        raise ValueError("no server")

    env.other.open = refuse
    async with rolled_back():
        await query(sql="before")
        error = await raised_by(asyncopation.setup())
        await query(sql="after")
    return error, [str(s.sql) for s in env.default.statements if s.kind == "fetch_all"]


async def garbage_of_a_loss(env: ExecEnv) -> bool:
    """Whether what the caller had is gone with the error, without the collector of cycles."""

    class Local:
        pass

    async def run() -> weakref.ref[Local]:
        local = Local()
        found = weakref.ref(local)
        try:
            async with rolled_back():
                env.default.fail_next("rollback_to_savepoint", ValueError("no such savepoint"))
        except RuntimeError:
            pass
        else:
            raise AssertionError("nothing raised")
        return found

    gc.disable()
    try:
        return (await run())() is None
    finally:
        gc.enable()


async def garbage_of_a_failed_statement(env: ExecEnv) -> bool:
    """Whether what the caller had is gone with the error of its statement, without the collector of cycles."""

    class Local:
        pass

    async def run() -> weakref.ref[Local]:
        local = Local()
        env.default.results_by_sql["refused"] = ValueError("refused")
        with suppress(ValueError):
            await query(sql="refused")
        del env.default.results_by_sql["refused"]
        return weakref.ref(local)

    async with rolled_back():
        gc.disable()
        try:
            found = await run()
            await yield_to_the_loop()
            return found() is None
        finally:
            gc.enable()


async def query_after_the_loop_was_closed() -> Any:
    """A loop that was closed without leaving ``rolled_back()`` does not count any more. Asked before anything purges
    it, as Django's connection does."""
    loop = asyncio.new_event_loop()

    def enter() -> None:
        loop.run_until_complete(rolled_back("other").__aenter__())
        loop.close()

    await asyncio.to_thread(enter)
    still = registry.is_rolled_back("other")
    found = await query(), still
    registry.purge_closed_loops()
    registry.take_leaked()
    return found


def name_of_type(value: object) -> str:
    return type(value).__name__

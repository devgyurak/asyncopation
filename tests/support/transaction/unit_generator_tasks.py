"""Scenarios of an async generator that holds a block and whose steps run in different tasks (#98,
ADR-0001 Decision 3), over the gated recording drivers of ``execenv``.

Each function only observes and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import contextvars
import gc
import sys
import warnings
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AsyncExitStack, aclosing, asynccontextmanager, nullcontext
from dataclasses import dataclass
from functools import partial
from typing import Any, cast

from asyncopation.connection import executor as executors
from asyncopation.connection import registry
from asyncopation.connection.executor import PinnedExecutor, current_executor, pin
from asyncopation.transaction import async_atomic, on_commit
from tests.support.aio import collect
from tests.support.executors.fakes import ExecEnv
from tests.support.transaction.unit_atomic import ALIAS, SELECT, kinds
from tests.support.transaction.unit_records import in_flight_is, settle
from tests.support.transaction.unit_script import raised_by

INSIDE = "INSERT inside"
OTHER = "other"
OPENERS = {"async_atomic": async_atomic, "pin": pin}

type Use = Callable[[], Awaitable[Any]]


async def _statement(alias: str = ALIAS) -> None:
    await current_executor(alias).execute(INSIDE, None)


async def _stream() -> None:
    async with current_executor(ALIAS).stream(SELECT, None, 10) as chunks:
        await collect(chunks)


async def _block() -> None:
    async with async_atomic():
        pass


async def _hook() -> None:
    await on_commit(partial(print, "never"))


async def _helper() -> None:
    await _statement()


USES: dict[str, Use] = {
    "statement": _statement,
    "stream": _stream,
    "block": _block,
    "on_commit": _hook,
    "statement in a helper": _helper,
}


async def _steps(opener: str, use: Use, errors: list[BaseException | None]) -> AsyncGenerator[int]:
    """Opens the block in its first step and runs ``use`` in the second, inside the block."""
    async with OPENERS[opener](ALIAS):
        yield 1
        errors.append(await raised_by(use()))
        yield 2


async def _left_in_flight() -> int:
    """Units in flight once the loop finalized what a refused exit left (its owner task is done)."""
    gc.collect()
    await settle(in_flight_is(0))
    return registry.in_flight(ALIAS)


async def _in_a_task(step: Awaitable[Any]) -> Any:
    async def run() -> Any:
        return await step

    return await asyncio.create_task(run())


@dataclass(frozen=True)
class SecondStep:
    error: BaseException | None
    """What the use in the second step raised."""
    borrows: int
    """Connections taken from the pool in the second step."""
    sent: list[str]
    """The calls the driver got in the second step."""
    in_flight: int
    """Units in flight once the generator was closed."""


async def second_step_in_another_task(env: ExecEnv, what: str, opener: str) -> SecondStep:
    errors: list[BaseException | None] = []
    steps = _steps(opener, USES[what], errors)
    await _in_a_task(anext(steps))
    borrows, sent = env.default.borrows, len(kinds(env))
    await _in_a_task(anext(steps))
    seen = env.default.borrows - borrows, kinds(env)[sent:]
    await raised_by(_in_a_task(steps.aclose()))
    return SecondStep(errors[0], *seen, await _left_in_flight())


async def second_step_inside_the_drivers_own_block(env: ExecEnv) -> SecondStep:
    """The task that runs the second step holds a block of its own on the alias."""
    errors: list[BaseException | None] = []
    steps = _steps("async_atomic", _statement, errors)
    await _in_a_task(anext(steps))

    async def second() -> tuple[int, list[str]]:
        async with async_atomic():
            borrows, sent = env.default.borrows, len(kinds(env))
            await anext(steps)
            return env.default.borrows - borrows, kinds(env)[sent:]

    seen = await asyncio.create_task(second())
    await raised_by(_in_a_task(steps.aclose()))
    return SecondStep(errors[0], *seen, await _left_in_flight())


async def exit_part_of_a_context_manager_in_another_task(env: ExecEnv) -> SecondStep:
    """``asynccontextmanager``: entered in one task and left in another; the statement after its
    ``yield`` is still inside the block (as in the teardown of a fixture)."""
    errors: list[BaseException | None] = []

    @asynccontextmanager
    async def managed() -> AsyncGenerator[None]:
        async with async_atomic():
            yield
            errors.append(await raised_by(_statement()))

    block = managed()
    await _in_a_task(block.__aenter__())
    borrows, sent = env.default.borrows, len(kinds(env))
    await raised_by(_in_a_task(block.__aexit__(None, None, None)))
    inserted = [kind for kind in kinds(env)[sent:] if kind == "execute"]
    return SecondStep(errors[0], env.default.borrows - borrows, inserted, await _left_in_flight())


async def second_step_of(env: ExecEnv, shape: str) -> SecondStep:
    """The second step of a generator, run by a task whose Context knows nothing of the block:
    ``"nested block"`` (the generator's block is a savepoint of the first task's transaction),
    ``"a block after a nested one"`` (its own block, once a nested one in it ended),
    ``"block in a context manager"`` (opened by an ``asynccontextmanager`` it uses) or
    ``"block in an inner generator"`` (opened by a generator it iterates)."""
    errors: list[BaseException | None] = []
    stop = asyncio.Event()
    outside = contextvars.copy_context()

    @asynccontextmanager
    async def managed() -> AsyncGenerator[None]:
        async with async_atomic():
            yield

    async def inner() -> AsyncGenerator[int]:
        async with async_atomic():
            yield 1

    async def generator() -> AsyncGenerator[int]:
        match shape:
            case "nested block":
                async with async_atomic():
                    yield 1
                    errors.append(await raised_by(_statement()))
            case "a block after a nested one":
                async with async_atomic():
                    async with async_atomic():
                        pass
                    yield 1
                    errors.append(await raised_by(_statement()))
            case "block in a context manager":
                async with managed():
                    yield 1
                    errors.append(await raised_by(_statement()))
            case "block in an inner generator":
                async with aclosing(inner()) as rows:
                    async for _row in rows:
                        yield 1
                        errors.append(await raised_by(_statement()))
            case _:
                raise ValueError(shape)
        yield 2

    steps = generator()
    ready = asyncio.Event()

    async def first(steps: AsyncGenerator[int]) -> None:
        async with async_atomic() if shape == "nested block" else nullcontext():
            await anext(steps)
            ready.set()
            await stop.wait()

    async def second(steps: AsyncGenerator[int]) -> None:
        await raised_by(anext(steps))

    owner = asyncio.create_task(first(steps))
    await asyncio.wait({owner, asyncio.create_task(ready.wait())}, return_when="FIRST_COMPLETED")
    borrows, sent = env.default.borrows, kinds(env).count("execute")
    await asyncio.create_task(second(steps), context=outside)
    seen = env.default.borrows - borrows, ["execute"] * (kinds(env).count("execute") - sent)
    stop.set()
    await raised_by(owner)
    await raised_by(steps.aclose())
    del steps
    return SecondStep(errors[0], *seen, await _left_in_flight())


_SHARED = "a shared instance"
_SHARED_IN_A_STACK = "a shared instance through AsyncExitStack"
_IN_A_STACK = "async_atomic through AsyncExitStack"
ABANDONED = ["async_atomic", "pin", _IN_A_STACK, _SHARED, _SHARED_IN_A_STACK]


@dataclass(frozen=True)
class Abandoned:
    error: BaseException | None
    """What the statement in the later step raised."""
    borrows: int
    """Connections taken from the pool from the later step on."""
    sent: list[str]
    """The calls the driver got from the later step on, up to the statement."""
    after_block: BaseException | None
    """What the generator's statement after the block raised."""
    rows: int
    """Generator rows left at the end."""
    in_flight: int


async def step_after_the_owner_task_is_gone(env: ExecEnv, opener: str, rounds: int) -> Abandoned:
    """The task of the first step ends and the loop turns ``rounds`` times before another task runs the
    second step, inside the block, and then the rest of the generator, outside it."""
    errors: list[BaseException | None] = []
    after: list[BaseException | None] = []
    shared = async_atomic()
    async with shared:  # entered before: from its second entry on, the instance counts as shared
        pass

    async def direct(manager: Any) -> AsyncGenerator[int]:
        try:
            async with manager:
                yield 1
                errors.append(await raised_by(_statement()))
                yield 2
        except RuntimeError:  # an exit no record is left for, or refused
            pass
        after.append(await raised_by(_statement()))

    async def stacked(manager: Any) -> AsyncGenerator[int]:
        try:
            async with AsyncExitStack() as stack:
                await stack.enter_async_context(manager)
                yield 1
                errors.append(await raised_by(_statement()))
                yield 2
        except RuntimeError:
            pass
        after.append(await raised_by(_statement()))

    steps = {
        "async_atomic": lambda: direct(async_atomic()),
        "pin": lambda: direct(pin(ALIAS)),
        _IN_A_STACK: lambda: stacked(async_atomic()),
        _SHARED: lambda: direct(shared),
        _SHARED_IN_A_STACK: lambda: stacked(shared),
    }[opener]()
    await _in_a_task(anext(steps))
    for _ in range(rounds):
        await asyncio.sleep(0)
    borrows, sent = env.default.borrows, len(kinds(env))
    await _in_a_task(anext(steps))
    seen = env.default.borrows - borrows, kinds(env)[sent:]
    await raised_by(_in_a_task(anext(steps)))
    left = await _left_in_flight()
    return Abandoned(errors[0], *seen, after[0], len(executors._generator_pins), left)


def _held_by(shared: Any) -> list[str]:
    """The generator function of each block ``shared`` still keeps the pin of."""
    return [entry.generator[1].co_name for entry in shared._held or ()]


async def pins_a_shared_instance_keeps(env: ExecEnv, ends: str) -> tuple[list[str], list[str]]:
    """Two generators hold blocks of one shared instance, the first one two nested ones; the first is
    then left, ``ends`` ``"in its task"`` or ``"once its task is gone"``. What the instance keeps before
    and after."""
    shared = async_atomic()

    async def two() -> AsyncGenerator[int]:
        async with shared, shared:
            yield 1

    async def one() -> AsyncGenerator[int]:
        async with shared:
            yield 1

    first, second = two(), one()

    if ends == "in its task":
        await anext(first)
        await asyncio.create_task(_step(second), context=contextvars.Context())
        before = _held_by(shared)
        await first.aclose()
    else:
        await _in_a_task(anext(first))
        await settle(in_flight_is(0))
        await asyncio.create_task(_step(second), context=contextvars.Context())
        before = _held_by(shared)
        await raised_by(first.aclose())
    after = _held_by(shared)
    await raised_by(second.aclose())
    return before, after


async def _step(steps: AsyncGenerator[int]) -> int:
    return await anext(steps)


async def outer_block_after_a_foreign_inner_step(env: ExecEnv) -> SecondStep:
    """A generator inside its own block finishes an inner generator that a task now gone had started
    inside another block; the outer generator's next step is then run by another task."""
    errors: list[BaseException | None] = []

    async def inner() -> AsyncGenerator[int]:
        async with async_atomic():
            yield 1

    async def outer(started: AsyncGenerator[int]) -> AsyncGenerator[int]:
        async with async_atomic():
            await raised_by(anext(started))
            yield 1
            errors.append(await raised_by(_statement()))
            yield 2

    started = inner()
    await _in_a_task(anext(started))
    await settle(in_flight_is(0))
    steps = outer(started)
    await _in_a_task(anext(steps))
    borrows, sent = env.default.borrows, kinds(env).count("execute")
    await _in_a_task(anext(steps))
    seen = env.default.borrows - borrows, ["execute"] * (kinds(env).count("execute") - sent)
    await raised_by(steps.aclose())
    del steps
    return SecondStep(errors[0], *seen, await _left_in_flight())


@dataclass(frozen=True)
class EndedInAnotherBlock:
    ready: bool
    """Whether the connection of the ``owner`` was returned (``"gone"``) or still in flight (the others)
    before the other task began."""
    refused: BaseException | None
    """What running the generator to its end raised."""
    sent: list[str]
    """The calls the driver got from there to the end of the task's own block."""
    own_borrows: int
    """Connections the statement after it, in the task's own block, took from the pool."""
    rows: int
    kept: list[str]
    in_flight: int


async def generator_ended_inside_a_block_of_its_shared_instance(
    env: ExecEnv, owner: str, entered_by: str
) -> EndedInAnotherBlock:
    """A generator, or an ``inner`` one it iterates to its end, entered a shared instance into the
    ``AsyncExitStack`` of the first; a task inside its own block of that instance runs it to its end and
    then executes one statement. The ``owner`` task of the first step is ``"alive"``, has ``"ended"`` (done
    but still referenced, which keeps its pin), or is ``"gone"`` (freed, and its pin returned)."""
    shared, stop, ready = async_atomic(), asyncio.Event(), asyncio.Event()

    async def inner(stack: AsyncExitStack[Any]) -> AsyncGenerator[int]:
        await stack.enter_async_context(shared)
        yield 1

    async def generator() -> AsyncGenerator[int]:
        async with AsyncExitStack() as stack:
            if entered_by == "inner":
                async for _ in inner(stack):
                    pass
            else:
                await stack.enter_async_context(shared)
            yield 1

    steps = generator()

    async def first() -> None:
        await anext(steps)
        ready.set()
        if owner == "alive":
            await stop.wait()

    async def second() -> tuple[BaseException | None, list[str], int]:
        async with shared:
            sent = len(kinds(env))
            refused = await raised_by(anext(steps))
            borrows = env.default.borrows
            await _statement()
            own_borrows = env.default.borrows - borrows
        return refused, kinds(env)[sent:], own_borrows

    tasks = [asyncio.create_task(first())]
    await ready.wait()
    if owner != "alive":
        await tasks[0]
    if owner == "gone":
        tasks.clear()
    is_ready = await settle(in_flight_is(0 if owner == "gone" else 1))
    refused, sent, own_borrows = await asyncio.create_task(second(), context=contextvars.Context())
    stop.set()
    await asyncio.gather(*tasks)
    tasks.clear()
    left = await _left_in_flight()
    return EndedInAnotherBlock(
        is_ready, refused, sent, own_borrows, len(executors._generator_pins), _held_by(shared), left
    )


async def fixture_teardown_after_its_setup_task_is_gone(env: ExecEnv) -> SecondStep:
    """``asynccontextmanager`` entered in a task that ends before another task leaves it."""
    errors: list[BaseException | None] = []

    @asynccontextmanager
    async def managed() -> AsyncGenerator[None]:
        async with async_atomic():
            yield
            errors.append(await raised_by(_statement()))

    block = managed()
    await _in_a_task(block.__aenter__())
    await settle(in_flight_is(0))
    borrows, sent = env.default.borrows, len(kinds(env))
    await raised_by(_in_a_task(block.__aexit__(None, None, None)))
    return SecondStep(
        errors[0], env.default.borrows - borrows, kinds(env)[sent:], await _left_in_flight()
    )


def rows_of_a_generator_freed_without_its_exit(env: ExecEnv) -> tuple[int, int]:
    """Generator rows while a generator is suspended inside its block, and after its loop was closed and
    the generator freed: its exit never runs."""
    loop = asyncio.new_event_loop()

    async def generator() -> AsyncGenerator[int]:
        async with async_atomic():
            yield 1

    async def first(steps: AsyncGenerator[int]) -> int:
        return await anext(steps)

    steps = generator()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # the generator is never closed
        loop.run_until_complete(first(steps))
        inside = len(executors._generator_pins)
        loop.close()
        del steps
        gc.collect()
    registry.purge_closed_loops()
    registry.take_leaked()  # left open on purpose
    return inside, len(executors._generator_pins)


class _Collected:
    """Stands for a pin nobody holds any more."""


async def second_step_with_a_stale_row(
    env: ExecEnv, left_by: str
) -> tuple[BaseException | None, SecondStep]:
    """A row a freed generator left under the id of a new generator's frame, ``left_by``
    ``"another function"`` for a pin another task still holds, or ``"the same function"`` for a pin
    that was collected: what the new generator's first statement, outside any block, raised; then the
    second step of the block it opens, run by another task."""
    errors: list[BaseException | None] = []
    held, stop = asyncio.Event(), asyncio.Event()
    pins: list[executors.PinnedExecutor] = []

    async def holder() -> None:
        async with pin(ALIAS) as executor:
            pins.append(executor)
            held.set()
            await stop.wait()

    async def generator() -> AsyncGenerator[int]:
        frame = sys._getframe()
        key = (ALIAS, id(frame))
        stale = {
            "another function": (_statement.__code__, pins.pop()),
            "the same function": (frame.f_code, _Collected()),
        }
        code, holder_pin = stale[left_by]
        row = executors._GeneratorRow(key, code, cast(Any, holder_pin))
        row.blocks = 1
        executors._generator_pins[key] = row
        del stale, holder_pin
        errors.append(await raised_by(_statement()))
        async with async_atomic():
            yield 1
            errors.append(await raised_by(_statement()))
            yield 2

    owner = asyncio.create_task(holder())
    await held.wait()
    steps = generator()
    await _in_a_task(anext(steps))
    borrows, sent = env.default.borrows, len(kinds(env))
    await _in_a_task(anext(steps))
    seen = env.default.borrows - borrows, kinds(env)[sent:]
    stop.set()
    await owner
    await raised_by(steps.aclose())
    del steps
    return errors[0], SecondStep(errors[1], *seen, await _left_in_flight())


@dataclass(frozen=True)
class Unaffected:
    errors: list[BaseException | None]
    borrows: int
    """Connections of the alias the statement took from the pool."""
    left: int
    """Generator-opened pins still recorded at the end."""


async def statement_elsewhere(env: ExecEnv, where: str) -> Unaffected:
    """While a generator suspended in another task holds a block on ``default``, one statement
    runs ``where``: ``"another task"`` (outside the generator), ``"another alias"`` (in the
    generator's second step, run by another task), ``"the owner's step"`` (its second step, run
    by the task that ran the first), or ``"after the block"`` (a later step, run by another task
    once the block ended)."""
    errors: list[BaseException | None] = []
    driver = env.other if where == "another alias" else env.default

    async def generator() -> AsyncGenerator[int]:
        async with async_atomic():
            yield 1
            if where in ("another alias", "the owner's step"):
                errors.append(await raised_by(_statement(OTHER if driver is env.other else ALIAS)))
        yield 2
        if where == "after the block":
            errors.append(await raised_by(_statement()))
        yield 3

    steps = generator()
    match where:
        case "another task":
            await _in_a_task(anext(steps))
            borrows = driver.borrows
            errors.append(await raised_by(_in_a_task(_statement())))
        case "another alias":
            await _in_a_task(anext(steps))
            borrows = driver.borrows
            await raised_by(_in_a_task(anext(steps)))
        case "the owner's step":
            await anext(steps)
            borrows = driver.borrows
            await anext(steps)
        case "after the block":
            await anext(steps)
            await anext(steps)
            borrows = driver.borrows
            await _in_a_task(anext(steps))
        case _:
            raise ValueError(where)
    taken = driver.borrows - borrows
    await raised_by(steps.aclose())
    del steps
    await _left_in_flight()
    return Unaffected(errors, taken, len(executors._generator_pins))


@dataclass(frozen=True)
class Left:
    errors: list[BaseException | None]
    borrows: int
    """Connections the statements took from the pool."""
    rows: int
    """Generator rows left, while the errors (their tracebacks) are still referenced."""
    kept: list[str]
    """The generator function of each block the shared instance still keeps the pin of."""


async def driver_after_its_inner_generator_was_abandoned(env: ExecEnv) -> Left:
    """A generator that holds no block iterates one that does and breaks out of it; each step runs in a
    task of its own and the loop closes the inner generator. The outer one's statements after that."""
    errors: list[BaseException | None] = []
    kept: list[contextvars.Context] = []  # as a task started in the block keeps the pin alive

    async def inner() -> AsyncGenerator[int]:
        async with async_atomic():
            kept.append(contextvars.copy_context())
            yield 1
            yield 2

    async def outer() -> AsyncGenerator[int]:
        async for _ in inner():
            yield 1
            break
        yield 2
        for _ in range(3):
            errors.append(await raised_by(_statement()))
            yield 3

    steps = outer()
    for _ in range(2):
        await _in_a_task(anext(steps))
    await _left_in_flight()
    borrows = env.default.borrows
    for _ in range(3):
        await _in_a_task(anext(steps))
    left = Left(errors, env.default.borrows - borrows, len(executors._generator_pins), [])
    await steps.aclose()
    return left


async def block_left_by_the_generator_around(env: ExecEnv, owner: str) -> Left:
    """An inner generator enters a shared instance into the ``AsyncExitStack`` of the generator that
    iterates it, and ends; the outer one then leaves the block, in the task that opened it (``owner`` is
    ``"the same"``) or in another one once that is ``"gone"``. A last step runs a statement."""
    errors: list[BaseException | None] = []
    shared = async_atomic()
    async with shared:
        pass

    async def inner(stack: AsyncExitStack[Any]) -> AsyncGenerator[int]:
        await stack.enter_async_context(shared)
        yield 1

    async def outer() -> AsyncGenerator[int]:
        try:
            async with AsyncExitStack() as stack:
                async for _ in inner(stack):
                    pass
                yield 1
        except RuntimeError:  # no record is left
            pass
        errors.append(await raised_by(_statement()))
        yield 2

    steps = outer()
    if owner == "the same":
        await anext(steps)
    else:
        await _in_a_task(anext(steps))
        await _left_in_flight()
    borrows = env.default.borrows
    await (anext(steps) if owner == "the same" else _in_a_task(anext(steps)))
    left = Left(
        errors, env.default.borrows - borrows, len(executors._generator_pins), _held_by(shared)
    )
    await steps.aclose()
    return left


@dataclass(frozen=True)
class OtherPin:
    kept: bool
    """The row still counts its block after a block of another pin was left under the same key."""
    left: str
    """Which of two entries of one generator the exit of the first one's record removed."""


async def entries_of_two_pins(env: ExecEnv) -> OtherPin:
    """Leftovers can put the blocks of two pins under one generator key (a reused frame id): the exit
    of one must not count for the other."""
    shared = async_atomic()

    async def generator() -> AsyncGenerator[int]:
        async with shared:
            yield 1

    steps = generator()
    async with aclosing(steps):
        await anext(steps)
        held = shared._held
        assert held is not None
        (first,) = held
        other = cast("PinnedExecutor", object())
        executors.leave_generators(first.rows, other)
        kept = set(first.rows) <= set(executors._generator_pins)
        ((record,),) = shared._records.values()
        held.append(first._replace(executor=other))
        shared._leave_held(record, None)
        left = "the first" if [entry.executor for entry in held] == [other] else "the other"
        held[:] = [first]
    return OtherPin(kept, left)


async def rows_after_a_block_in_a_context_manager(env: ExecEnv) -> int:
    """A generator enters its block through an ``asynccontextmanager``; it is left once the owner task is
    gone. Generator rows left then."""

    @asynccontextmanager
    async def managed() -> AsyncGenerator[None]:
        async with async_atomic():
            yield

    async def generator() -> AsyncGenerator[int]:
        async with managed():
            yield 1

    steps = generator()
    await _in_a_task(anext(steps))
    await _left_in_flight()
    await raised_by(_in_a_task(steps.aclose()))
    return len(executors._generator_pins)


async def rows_around_a_nested_block(env: ExecEnv) -> list[int]:
    """Blocks counted for a generator inside a nested block, after it, and after the outer one."""
    counts: list[int] = []

    def count() -> None:
        counts.append(sum(row.blocks for row in executors._generator_pins.values()))

    async def generator() -> AsyncGenerator[int]:
        async with async_atomic():
            async with async_atomic():
                count()
            count()
        count()
        yield 1

    async with aclosing(generator()) as steps:
        await anext(steps)
    return counts


async def statement_beside_an_eager_task(env: ExecEnv, where: str) -> Left:
    """With ``asyncio.eager_task_factory`` (restored afterwards) a generator starts a task that inherits
    nothing. ``where`` the statement runs: ``"the generator"``, while the task holds a block, or ``"the
    task"``, while the generator holds one: neither block is around it."""
    errors: list[BaseException | None] = []
    stop = asyncio.Event()

    async def task() -> None:
        async with async_atomic() if where == "the generator" else nullcontext():
            if where == "the task":
                errors.append(await raised_by(_statement()))
            await stop.wait()

    async def generator() -> AsyncGenerator[int]:
        async with async_atomic() if where == "the task" else nullcontext():
            started = asyncio.create_task(task(), context=contextvars.Context())
            await settle(lambda: registry.in_flight(ALIAS) > 0)
            if where == "the generator":
                errors.append(await raised_by(_statement()))
            stop.set()
            await started
        yield 1

    loop = asyncio.get_running_loop()
    factory = loop.get_task_factory()
    borrows = env.default.borrows
    loop.set_task_factory(asyncio.eager_task_factory)
    try:
        await _in_a_task(anext(generator()))
    finally:
        loop.set_task_factory(factory)
    return Left(errors, env.default.borrows - borrows, len(executors._generator_pins), [])


async def own_generator_inside_a_foreign_step(env: ExecEnv) -> SecondStep:
    """A task runs the second step of a generator that is inside another task's block; that step resumes a
    generator which is inside a block of this very task, and which executes a statement."""
    errors: list[BaseException | None] = []
    stop = asyncio.Event()

    async def inner() -> AsyncGenerator[int]:
        async with async_atomic():
            yield 1
            errors.append(await raised_by(_statement()))
            yield 2

    async def outer(own: AsyncGenerator[int]) -> AsyncGenerator[int]:
        async with async_atomic():
            yield 1
            await anext(own)
            yield 2

    own = inner()
    steps = outer(own)

    async def first(steps: AsyncGenerator[int]) -> None:
        await anext(steps)
        await stop.wait()

    owner = asyncio.create_task(first(steps))
    await settle(in_flight_is(1))
    await anext(own)
    borrows, sent = env.default.borrows, len(kinds(env))
    await anext(steps)
    seen = env.default.borrows - borrows, kinds(env)[sent:]
    await own.aclose()
    stop.set()
    await owner
    await raised_by(steps.aclose())
    del steps
    return SecondStep(errors[0], *seen, await _left_in_flight())


async def children_of_a_foreign_step(env: ExecEnv) -> Left:
    """The second step, run by another task, starts two tasks (``gather``) that execute a statement."""
    errors: list[BaseException | None] = []

    async def generator() -> AsyncGenerator[int]:
        async with async_atomic():
            yield 1
            errors.extend(await asyncio.gather(*(raised_by(_statement()) for _ in range(2))))
            yield 2

    steps = generator()
    await _in_a_task(anext(steps))
    borrows = env.default.borrows
    await _in_a_task(anext(steps))
    taken = env.default.borrows - borrows
    await raised_by(_in_a_task(steps.aclose()))
    await _left_in_flight()
    return Left(errors, taken, len(executors._generator_pins), [])


async def stream_read_in_a_foreign_step(env: ExecEnv) -> BaseException | None:
    """A stream opened in the first step is read in the second, once the first step's task is gone."""
    errors: list[BaseException | None] = []

    async def generator() -> AsyncGenerator[int]:
        async with async_atomic(), current_executor(ALIAS).stream(SELECT, None, 10) as chunks:
            yield 1
            errors.append(await raised_by(collect(chunks)))
            yield 2

    steps = generator()
    await _in_a_task(anext(steps))
    await _left_in_flight()
    await _in_a_task(anext(steps))
    await raised_by(_in_a_task(steps.aclose()))
    await _left_in_flight()
    return errors[0]

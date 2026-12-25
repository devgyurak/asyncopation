"""Cores that yield ``Await`` (ADR-0023 Decision 6), and what the awaited code sees."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Generator
from dataclasses import dataclass
from typing import Any

from asyncopation.connection.executor import current_executor
from asyncopation.engine.runner import Atomic, Await, run_core, run_scopeless_core
from tests.support.connection_entry import has_entry
from tests.support.engine.evaluate import CompileEnv

type Runner = Callable[[Any], Awaitable[Any]]

RUNNERS: dict[str, Runner] = {
    "run_core": lambda core: run_core(core, "default"),
    "run_scopeless_core": run_scopeless_core,
}


@dataclass(frozen=True)
class Seen:
    same_task: bool
    compiling: bool
    pinned: bool


def awaiting(call: Callable[[], Awaitable[Any]], log: list[Any]) -> Generator[Any, Any, Any]:
    """Awaits ``call`` and notes an error or the end."""
    try:
        return (yield Await(call))
    except ValueError as error:
        log.append(str(error))
        return "handled"
    finally:
        log.append("closed")


def in_a_block(core: Generator[Any, Any, Any]) -> Generator[Any, Any, Any]:
    return (yield Atomic(core))


async def what_the_code_sees(runner: Runner, *, block: bool = False) -> Seen:
    task = asyncio.current_task()

    async def look() -> Seen:
        await asyncio.sleep(0)
        in_task = asyncio.current_task() is task
        return Seen(in_task, has_entry("default"), current_executor("default").pinned)

    core = awaiting(look, [])
    return await runner(in_a_block(core) if block else core)


async def failing() -> None:
    raise ValueError("the code failed")


async def cancelled_while_awaiting(env: CompileEnv, log: list[Any]) -> list[str]:
    """The driver's calls of a run in a block that is cancelled while the project's code waits."""
    reached = asyncio.Event()

    async def wait() -> None:
        reached.set()
        await asyncio.Event().wait()

    run = asyncio.create_task(_run(in_a_block(awaiting(wait, log))))
    await reached.wait()
    run.cancel()
    await asyncio.wait([run])
    log.append(run.cancelled())
    return env.default.kinds()


async def cancelled_without_a_connection(log: list[Any]) -> None:
    """The same in the phase that holds no connection (``run_scopeless_core``)."""
    reached = asyncio.Event()

    async def wait() -> None:
        reached.set()
        await asyncio.Event().wait()

    async def run() -> Any:
        return await run_scopeless_core(awaiting(wait, log))

    task = asyncio.create_task(run())
    await reached.wait()
    task.cancel()
    await asyncio.wait([task])
    log.append(task.cancelled())


async def _run(core: Generator[Any, Any, Any]) -> Any:
    return await run_core(core, "default")

"""A pin left open in an event loop that is stopped and closed without finalizing anything (third
review of #22): the per-Context record of open pins (``executor._live_pins``) must not keep a row
for it once the executor or the block is gone.

The loop runs in a thread of its own; the test's loop is not involved. With no running loop, what
the interpreter cannot raise (a block exit that needs a running loop, run while a coroutine is
collected) is caught here instead of reaching pytest as an unraisable-exception warning; the asyncio
"Task was destroyed but it is pending!" report goes to the logging module. Every function only
observes and returns an outcome; the tests assert. Only the scenario's own loop is forgotten by
the registry afterwards; the surrounding test's registry state is left as it was.
"""

from __future__ import annotations

import asyncio
import contextvars
import gc
import sys
import threading
import warnings
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from asyncopation.connection import executor as executors
from asyncopation.connection import registry
from asyncopation.connection.executor import pin

ALIAS = "default"


def raised_where(error: BaseException) -> str:
    """``"<type> in <function>"``: the exception's type and the innermost Python function of its
    traceback (where it was raised)."""
    frame = error.__traceback__
    while frame is not None and frame.tb_next is not None:
        frame = frame.tb_next
    where = frame.tb_frame.f_code.co_name if frame is not None else "?"
    return f"{type(error).__name__} in {where}"


@contextmanager
def unraisable_kept() -> Generator[list[str]]:
    """Collect ``raised_where`` of the exceptions the interpreter reports as unraisable (and ignore
    warnings) while the block runs; both hooks are restored afterwards."""
    seen: list[str] = []
    previous = sys.unraisablehook

    def keep(unraisable: Any) -> None:
        seen.append(raised_where(unraisable.exc_value))

    sys.unraisablehook = keep
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            yield seen
    finally:
        sys.unraisablehook = previous


JOIN_TIMEOUT = 30.0
"""How long the caller waits for the thread; a thread still alive then is reported, not waited
for (it is a daemon: it cannot keep the test process alive)."""


@dataclass(frozen=True)
class ClosedLoopPin:
    rows_open: int
    """``len(_live_pins)`` while the block was open (the scenario is what it claims)."""
    rows_after: int
    """``len(_live_pins)`` once the loop was closed and garbage collected."""
    executor_kept: bool
    """The scenario keeps a strong reference to the executor until after it looked."""
    error: str | None
    """The type name of what the loop's task raised (``None``: it was left pending)."""
    thread_exited: bool
    """The thread ended within ``JOIN_TIMEOUT``."""
    executor_closed: bool | None
    """``keep_executor``: the kept executor's ``closed`` once the loop was collected (``None``
    when it was not kept)."""
    unraisable: list[str]
    """``raised_where`` of what the interpreter reported as unraisable meanwhile (an exit that
    needs a running loop raises while the collected coroutine is closed)."""


async def _with_block(
    loop: asyncio.AbstractEventLoop, kept: list[Any], out: dict[str, Any]
) -> None:
    """``async with pin()``: collecting the coroutine runs the block's exit (without a loop)."""
    never = asyncio.Event()
    try:
        async with pin(ALIAS) as executor:
            kept.append(executor)
            out["rows_open"] = len(executors._live_pins)
            loop.stop()
            await never.wait()
    finally:
        loop.stop()  # also when pin() raised: run_forever() must return


async def _entered_only(
    loop: asyncio.AbstractEventLoop, kept: list[Any], out: dict[str, Any]
) -> None:
    """``pin().__aenter__()`` only: collecting the coroutine runs no exit at all (the pin's async
    generator is freed by its finalizer hook, which does nothing on a closed loop)."""
    never = asyncio.Event()
    try:
        manager = pin(ALIAS)
        kept.append(await manager.__aenter__())
        out["rows_open"] = len(executors._live_pins)
        loop.stop()
        await never.wait()
    finally:
        loop.stop()  # also when pin() raised: run_forever() must return


def forget_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Drop the registry's entries of ``loop`` (a loop closed by the scenario), leaving those of
    every other loop - the surrounding test's - alone."""
    for table in (registry._entries, registry._flights, registry._pins):
        for key in [key for key in table if key[1] is loop]:
            del table[key]
    registry._leaked[:] = [key for key in registry._leaked if key[1] is not loop]
    registry._closing_loops.pop(loop, None)
    registry._pins_closed.discard(loop)


def pin_left_open_in_a_closed_loop(
    how: str, keep_executor: bool, join_timeout: float = JOIN_TIMEOUT
) -> ClosedLoopPin:
    """``how``: ``"async_with"`` or ``"entered"``. A daemon thread runs a new loop with one task
    that opens a pin, stops the loop and waits forever (if ``pin()`` raises, the task stops the
    loop and ends with that error); the loop is closed (no ``shutdown_asyncgens``), the task
    dropped, garbage collected. ``keep_executor``: hold the executor meanwhile (only the block's
    exit can then remove its row). Afterwards the rows the scenario added to ``_live_pins`` and
    the registry entries of its loop are dropped; nothing of the surrounding test is touched."""
    out: dict[str, Any] = {}
    kept: list[Any] = []
    rows_before = set(executors._live_pins)

    def run() -> None:
        loop = out["loop"] = asyncio.new_event_loop()
        body = _with_block if how == "async_with" else _entered_only
        task = loop.create_task(body(loop, kept, out))
        loop.run_forever()
        if task.done() and not task.cancelled() and task.exception() is not None:
            out["error"] = type(task.exception()).__name__
        del task
        loop.close()
        if not keep_executor:
            kept.clear()
        gc.collect()
        out["rows_after"] = len(executors._live_pins)
        if kept:
            out["closed"] = kept[0].closed

    with unraisable_kept() as unraisable:
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(join_timeout)
        exited = not thread.is_alive()
        gc.collect()
    outcome = ClosedLoopPin(
        out.get("rows_open", 0),
        out.get("rows_after", -1),
        keep_executor,
        out.get("error"),
        exited,
        out.get("closed"),
        list(unraisable),
    )
    kept.clear()
    gc.collect()
    for key in set(executors._live_pins) - rows_before:  # rows a broken exit left behind
        del executors._live_pins[key]
    if "loop" in out:
        forget_loop(out.pop("loop"))
    return outcome


async def registry_open(alias: str) -> None:
    """Open ``alias`` on the running loop (as a first query would)."""
    from asyncopation.connection.lifecycle import ensure_driver

    await ensure_driver(alias)


def opened_here(alias: str) -> bool:
    """The registry still has an entry of ``alias`` for the running loop."""
    return (alias, asyncio.get_running_loop()) in registry._entries


@dataclass(frozen=True)
class DrivenExit:
    """A block's exit run inside its task's Context while no loop is running."""

    error: str | None
    """``raised_where`` of what the exit raised: the registry's accounting of the block
    (``statement_finished``) needs a running loop, and its error is the one that propagates."""
    closed: bool
    """The executor is closed afterwards (its connection went back to the pool)."""
    entry_in_context: bool
    """The task's Context still maps ``default`` to the executor afterwards."""
    rows_after: int


def exit_without_a_running_loop() -> DrivenExit:
    """In a thread: a new loop runs a task that enters ``pin("default")`` and returns (the block
    stays open); with the loop no longer running, the block's ``__aexit__`` is driven by hand
    inside that task's Context (it never suspends: no stream is open). The loop is closed and its
    registry entries dropped afterwards."""
    out: dict[str, Any] = {}

    async def enter() -> tuple[Any, Any, contextvars.Context]:
        manager = pin(ALIAS)
        executor = await manager.__aenter__()
        running = asyncio.current_task()
        assert running is not None
        return manager, executor, running.get_context()

    def run() -> None:
        loop = out["loop"] = asyncio.new_event_loop()
        manager, executor, context = loop.run_until_complete(enter())
        exiting = manager.__aexit__(None, None, None)
        try:
            context.run(exiting.send, None)
        except StopIteration:
            out["error"] = None
        except Exception as exc:
            out["error"] = raised_where(exc)
        out["closed"] = executor.closed
        out["entry"] = context.run(executors._pinned.get).get(ALIAS) is executor
        out["rows_after"] = len(executors._live_pins)
        loop.close()

    rows_before = set(executors._live_pins)
    with unraisable_kept():
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(JOIN_TIMEOUT)
    for key in set(executors._live_pins) - rows_before:
        del executors._live_pins[key]
    if "loop" in out:
        forget_loop(out.pop("loop"))
    return DrivenExit(
        out.get("error", "<not run>"),
        out.get("closed", False),
        out.get("entry", True),
        out.get("rows_after", -1),
    )

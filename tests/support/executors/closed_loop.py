"""A pin left open in an event loop that is stopped and closed without finalizing anything (third
review of #22): the per-Context record of open pins (``executor._live_pins``) must not keep a row
for it once the executor or the block is gone.

The loop runs in a thread of its own; the test's loop is not involved. With no running loop, what
the interpreter cannot raise (a block exit that needs a running loop, run while a coroutine is
collected) is caught here instead of reaching pytest as an unraisable-exception warning; the asyncio
"Task was destroyed but it is pending!" report goes to the logging module. Every function only
observes and returns an outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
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


@contextmanager
def unraisable_kept() -> Generator[list[str]]:
    """Collect the type names of the exceptions the interpreter reports as unraisable (and ignore
    warnings) while the block runs; both hooks are restored afterwards."""
    seen: list[str] = []
    previous = sys.unraisablehook

    def keep(unraisable: Any) -> None:
        seen.append(type(unraisable.exc_value).__name__)

    sys.unraisablehook = keep
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            yield seen
    finally:
        sys.unraisablehook = previous


@dataclass(frozen=True)
class ClosedLoopPin:
    rows_open: int
    """``len(_live_pins)`` while the block was open (the scenario is what it claims)."""
    rows_after: int
    """``len(_live_pins)`` once the loop was closed and garbage collected."""
    executor_kept: bool
    """The scenario keeps a strong reference to the executor until after it looked."""


async def _with_block(
    loop: asyncio.AbstractEventLoop, kept: list[Any], out: dict[str, int]
) -> None:
    """``async with pin()``: collecting the coroutine runs the block's exit (without a loop)."""
    never = asyncio.Event()
    async with pin(ALIAS) as executor:
        kept.append(executor)
        out["rows_open"] = len(executors._live_pins)
        loop.stop()
        await never.wait()


async def _entered_only(
    loop: asyncio.AbstractEventLoop, kept: list[Any], out: dict[str, int]
) -> None:
    """``pin().__aenter__()`` only: collecting the coroutine runs no exit at all (the pin's async
    generator is freed by its finalizer hook, which does nothing on a closed loop)."""
    never = asyncio.Event()
    manager = pin(ALIAS)
    kept.append(await manager.__aenter__())
    out["rows_open"] = len(executors._live_pins)
    loop.stop()
    await never.wait()


def pin_left_open_in_a_closed_loop(how: str, keep_executor: bool) -> ClosedLoopPin:
    """``how``: ``"async_with"`` or ``"entered"``. A thread runs a new loop with one task that
    opens a pin, stops the loop and waits forever; the loop is closed (no ``shutdown_asyncgens``),
    the task dropped, garbage collected. ``keep_executor``: hold the executor meanwhile (only the
    block's exit can then remove its row). The registry entries of that loop are dropped at the
    end (``registry.reset()`` forgets drivers of the closed loop)."""
    out: dict[str, int] = {}
    kept: list[Any] = []

    def run() -> None:
        loop = asyncio.new_event_loop()
        body = _with_block if how == "async_with" else _entered_only
        task = loop.create_task(body(loop, kept, out))
        loop.run_forever()
        del task
        loop.close()
        if not keep_executor:
            kept.clear()
        gc.collect()
        out["rows_after"] = len(executors._live_pins)

    with unraisable_kept():
        thread = threading.Thread(target=run)
        thread.start()
        thread.join()
        gc.collect()
    outcome = ClosedLoopPin(out.get("rows_open", 0), out.get("rows_after", -1), keep_executor)
    kept.clear()
    gc.collect()
    executors._live_pins.clear()  # a row a broken exit left behind must not reach later tests
    registry.reset()
    return outcome

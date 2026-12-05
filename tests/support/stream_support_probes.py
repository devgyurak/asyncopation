"""Probes of the stream-exit test helpers themselves (`tests/support/logs.py`, `wire.py`,
`aio.py`, `live_backend.py`, `executors/rollback_streams.py`, `mysql_stream_rollback.py`,
`mysql_contract_streams.py`), for `tests/unit/support`."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from typing import Any

from tests.support.executors.fakes import GatedDriver
from tests.support.executors.rollback_streams import record_controls
from tests.support.logs import captured_logs

_LOGGER = "asyncopation.tests.probe"


async def records_from_a_task_and_from_a_timer() -> dict[str, bool]:
    """One record logged inside a task, one from a `loop.call_later` callback."""
    logger = logging.getLogger(_LOGGER)
    fired = asyncio.Event()

    def from_timer() -> None:
        logger.warning("timer")
        fired.set()

    with captured_logs(_LOGGER) as records:
        logger.warning("task")
        asyncio.get_running_loop().call_later(0, from_timer)
        await fired.wait()
    return {r.getMessage(): bool(getattr(r, "in_task", None)) for r in records}


@dataclass(frozen=True)
class RecordedControls:
    seen: list[tuple[int, bool]]
    passed_after_begin: bool
    passed_after_rollback: bool
    failure: BaseException | None


async def controls_recorded_for_begin_and_rollback() -> RecordedControls:
    """Two control calls on a gated driver with one stream open and a held close: the first is the
    BEGIN, the second the ROLLBACK."""
    driver = GatedDriver("default")
    hold = driver.hold_stream_closes()
    passed = asyncio.Event()
    seen = record_controls(driver, hold, passed=passed)
    assert driver.control_during is not None
    await driver.control_during()
    after_begin = passed.is_set()
    driver.streams_open = 1
    failure = None
    try:
        await driver.control_during()
    except BaseException as exc:  # recorded, not raised: the probe reports it
        failure = exc
    return RecordedControls(seen, after_begin, passed.is_set(), failure)


# --------------------------------------------------------------------------- more helpers
@dataclass(frozen=True)
class WireSpies:
    writes: list[int]
    aborts: list[int]
    written: list[bytes]  # what reached the spied connection's own `_write_bytes`
    aborted: int  # calls that reached the transport's own `abort()`


async def wire_spies_on_a_fake_connection() -> WireSpies:
    """`count_writes` / `count_aborts` on a stand-in asyncmy connection: two writes, one abort."""
    from tests.support.wire import count_aborts, count_writes

    written: list[bytes] = []
    aborted: list[int] = []

    class Transport:
        def abort(self) -> None:
            aborted.append(1)

    class Raw:
        _transport = Transport()

        def _write_bytes(self, data: bytes) -> None:
            written.append(data)

    raw = Raw()
    writes, aborts = count_writes(raw), count_aborts(raw)
    raw._write_bytes(b"abc")
    raw._write_bytes(b"de")
    raw._transport.abort()
    return WireSpies(writes, aborts, written, len(aborted))


async def cancelling_after_a_swallowed_cancellation() -> tuple[int, bool]:
    """(`cancelling()` after `swallow_a_cancellation()`, whether the task ended normally)."""
    from tests.support.aio import swallow_a_cancellation

    async def runner() -> int:
        await swallow_a_cancellation()
        task = asyncio.current_task()
        assert task is not None
        return task.cancelling()

    task = asyncio.create_task(runner())
    count = await task
    return count, not task.cancelled()


async def where_a_cancelled_task_is_after_yielding() -> list[str]:
    """A task waits; it is cancelled and the caller yields to the loop: the task's handler and the
    step after it (a new wait) have run by then."""
    from tests.support.aio import yield_to_the_loop

    steps: list[str] = []
    ready = asyncio.Event()

    async def waiter() -> None:
        try:
            ready.set()
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            steps.append("handled")
            await asyncio.Event().wait()  # the next suspension point, as a wait in an exit

    task = asyncio.create_task(waiter())
    await ready.wait()
    task.cancel()
    await yield_to_the_loop()
    seen = list(steps)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    return seen


def chain_lookups() -> tuple[bool, bool, bool]:
    """`_in_chain` finds an error through `__cause__` and `__context__`, not an unrelated one."""
    from tests.support.mysql_contract_streams import _in_chain

    body = ValueError("body")
    caused = RuntimeError("caused")
    caused.__cause__ = body
    implicit = RuntimeError("implicit")
    implicit.__context__ = caused
    return _in_chain(caused, body), _in_chain(implicit, body), _in_chain(implicit, KeyError())


async def a_closing_task_left_running() -> tuple[bool, bool]:
    """`_closing_task` when the block fails while its task still runs: (task cancelled, done)."""
    from tests.support.mysql_stream_rollback import _closing_task

    seen: dict[str, asyncio.Task[None]] = {}
    with contextlib.suppress(LookupError):
        async with _closing_task(lambda: asyncio.sleep(3600)) as task:
            seen["task"] = task
            raise LookupError("the block failed")
    task = seen["task"]
    return task.cancelled(), task.done()


def paced_sql_on(monkeypatch: Any, *, mysql_family: bool) -> str:
    """`paced_rows_sql(3, 0.5)` as the MySQL family or PostgreSQL gets it."""
    from tests.support import live_backend

    monkeypatch.setattr(live_backend, "IS_MYSQL_FAMILY", mysql_family)
    return live_backend.paced_rows_sql(3, 0.5)


def lowered_bounds_on_the_mysql_family(monkeypatch: Any) -> tuple[float, float]:
    """The executor's `STREAM_CLOSE_WAIT` and the MySQL driver's `_RECOVERY_TIMEOUT` after
    `lower_drain_bounds` on the MySQL family."""
    from asyncopation.connection import executor
    from asyncopation.drivers.mysql import connection
    from tests.support import live_backend

    monkeypatch.setattr(live_backend, "IS_MYSQL_FAMILY", True)
    live_backend.lower_drain_bounds(monkeypatch)
    return executor.STREAM_CLOSE_WAIT, connection._RECOVERY_TIMEOUT


def interrupted_sql_on(monkeypatch: Any, vendor: str) -> str | BaseException:
    """`interrupted_sql("SELECT n FROM t", 0.7)` for `vendor`, or the error it raises."""
    from tests.support import live_backend

    monkeypatch.setattr(live_backend, "VENDOR", vendor)
    try:
        return live_backend.interrupted_sql("SELECT n FROM t", 0.7)
    except ValueError as error:
        return error


def debug_records_and_level() -> tuple[list[str], int, int]:
    """A DEBUG record of a child logger inside `captured_logs`: (messages, the logger's level
    inside, after)."""
    child = logging.getLogger(f"{_LOGGER}.child")
    parent = logging.getLogger(_LOGGER)
    with captured_logs(_LOGGER) as records:
        inside = parent.level
        child.debug("detail")
    return [r.getMessage() for r in records], inside, parent.level

"""Scenarios of the rollback gate of ``PinnedExecutor`` (ADR-0001 Decision 10b amendment, ADR-0011
Decision 8): while ``executor.transaction.needs_rollback`` is true, statements, streams and
savepoint calls are refused with Django's broken-transaction error; BEGIN / COMMIT / ROLLBACK are
not. Also the public ``check_owner()`` and ``close_streams()``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from asyncopation.connection import hooks
from asyncopation.connection.executor import pin
from tests.support.executors.fakes import ExecEnv
from tests.support.executors.ops import call, in_gather_child, kinds_of
from tests.support.hooks.events import Recorder
from tests.support.transaction.unit_script import raised_by

ALIAS = "default"
BROKEN_MESSAGE = (
    "An error occurred in the current transaction. You can't execute queries until the end of "
    "the 'atomic' block."
)
"""Django's ``validate_no_broken_transaction`` message."""

GATED = [
    "fetch_all",
    "execute",
    "execute_many",
    "stream",
    "enter_stream",
    "savepoint",
    "release_savepoint",
    "rollback_to_savepoint",
]
UNGATED = ["begin", "commit", "rollback"]


@dataclass
class MarkedState:
    """A ``TransactionState`` (the Protocol of ``connection.executor``) set by hand."""

    needs_rollback: bool = True
    rollback_exc: BaseException | None = None

    def forget_rollback_exc(self) -> None:
        self.rollback_exc = None


@dataclass(frozen=True)
class Gated:
    error: BaseException | None
    cause: BaseException
    events: list[Any]
    sent: list[str]
    """What reached the driver during the call."""


async def _use(executor: Any, op: str, entering: Any) -> Any:
    if op == "enter_stream":
        async with entering:
            return None
    return await call(executor, op)


async def use_with_state(env: ExecEnv, op: str, *, needs_rollback: bool = True) -> Gated:
    """``op`` on a pinned executor (inside a transaction) whose ``transaction`` slot holds a state
    with ``needs_rollback``; observed by a recording observer."""
    cause = ValueError("earlier failure")
    recorder = Recorder()
    async with pin(ALIAS) as executor:
        await executor.begin()
        entering = executor.stream("SELECT 1", None, 10)  # created before the mark: entered later
        executor.transaction = MarkedState(needs_rollback, cause)
        before = len(kinds_of(env.default))
        try:
            with hooks.observe(recorder):
                error = await raised_by(_use(executor, op, entering))
        finally:
            executor.transaction = None
        sent = kinds_of(env.default)[before:]
    return Gated(error, cause, list(recorder.events), sent)


async def child_use_of_a_marked_pin(env: ExecEnv, op: str) -> BaseException | None:
    """A ``gather`` child of the owner runs ``op`` on a marked pin."""
    async with pin(ALIAS) as executor:
        await executor.begin()
        executor.transaction = MarkedState(True, ValueError("earlier failure"))
        try:
            return await raised_by(in_gather_child(call(executor, op)))
        finally:
            executor.transaction = None


async def busy_use_of_a_marked_pin(env: ExecEnv) -> BaseException | None:
    """The owner runs a statement on a marked pin while its own stream is open (busy)."""
    async with pin(ALIAS) as executor:
        await executor.begin()
        env.default.queue([(1,), (2,)])
        async with executor.stream("SELECT 1", None, 1) as chunks:
            await chunks.__anext__()
            executor.transaction = MarkedState(True, ValueError("earlier failure"))
            try:
                return await raised_by(executor.fetch_all("SELECT 2", None))
            finally:
                executor.transaction = None


async def closed_use_of_a_marked_pin(env: ExecEnv) -> BaseException | None:
    """A statement on a pin whose block exited, with a marked state left on its slot."""
    async with pin(ALIAS) as executor:
        pass
    executor.transaction = MarkedState(True, ValueError("earlier failure"))
    return await raised_by(executor.fetch_all("SELECT 1", None))


async def check_owner_of(env: ExecEnv, where: str) -> BaseException | None:
    """``check_owner()`` called by the owner while a stream is open (``busy``), by a child task
    (``child``) or after the block exited (``closed``)."""

    async def check(executor: Any) -> None:
        executor.check_owner()

    async with pin(ALIAS) as executor:
        if where == "busy":
            env.default.queue([(1,), (2,)])
            async with executor.stream("SELECT 1", None, 1) as chunks:
                await chunks.__anext__()
                return await raised_by(check(executor))
        if where == "child":
            return await raised_by(in_gather_child(check(executor)))
    return await raised_by(check(executor))


@dataclass(frozen=True)
class StreamsClosed:
    error: BaseException | None
    closed: bool
    next_rows: Any


async def close_streams_of_an_open_stream(env: ExecEnv) -> StreamsClosed:
    """The owner closes its open stream with ``close_streams()``; the executor is usable again."""
    async with pin(ALIAS) as executor:
        env.default.queue([(1,), (2,)])
        stream = executor.stream("SELECT 1", None, 1)
        await stream.__aenter__()
        await stream.__anext__()
        error = await raised_by(executor.close_streams())
        rows = await executor.fetch_all("SELECT 2", None)
        return StreamsClosed(error, stream.closed, rows)

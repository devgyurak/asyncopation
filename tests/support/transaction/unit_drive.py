"""Scenarios of ``transaction.atomic.drive`` on a real pinned executor over the gated recording
driver (ADR-0011 Decision 3): which passthrough serves each control request, and the streams
closed before COMMIT / RELEASE SAVEPOINT / ROLLBACK TO SAVEPOINT."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any

from tests.support.executors.fakes import ExecEnv
from tests.support.transaction.unit_script import raised_by

ALIAS = "default"


def control_request(name: str) -> Any:
    """A control request by name (the request classes are private to ``transaction.core``)."""
    from asyncopation.transaction import core

    return {
        "begin": core._Begin(),
        "commit": core._Commit(),
        "rollback": core._Rollback(),
        "savepoint": core._SavepointCreate("s_x1"),
        "release": core._SavepointRelease("s_x1"),
        "rollback_to": core._SavepointRollback("s_x1"),
    }[name]


def logged(env: ExecEnv) -> list[tuple[str, str | None]]:
    """``(kind, sql)`` of every call the driver of ``default`` logged (a sid is the ``sql``)."""
    return [(statement.kind, statement.sql) for statement in env.default.statements]


def one_request_core(request: Any) -> Generator[Any, Any, str]:
    yield request
    return "served"


def catching_core(request: Any) -> Generator[Any, Any, str]:
    try:
        yield request
    except Exception as exc:
        return f"caught {type(exc).__name__}: {exc}"
    return "served"


@dataclass(frozen=True)
class Driven:
    result: Any
    error: BaseException | None
    logged: list[tuple[str, str | None]]
    stream_closed: bool = False

    @property
    def kinds(self) -> list[str]:
        return [kind for kind, _sql in self.logged]


async def drive_one(env: ExecEnv, name: str) -> Driven:
    """Drive a core that sends one control request ``name`` on a fresh pin."""
    from asyncopation.connection.executor import pin
    from asyncopation.transaction.atomic import drive

    async with pin(ALIAS) as executor:
        results: list[Any] = []

        async def run() -> None:
            results.append(await drive(one_request_core(control_request(name)), executor))

        error = await raised_by(run())
        return Driven(results[0] if results else None, error, logged(env))


async def drive_with_an_open_stream(
    env: ExecEnv, name: str, *, close_fails: bool = False
) -> Driven:
    """Inside a transaction, open a pinned stream, read one chunk, leave it open, then drive a core
    that sends ``name`` (and catches what that request raises)."""
    from asyncopation.connection.executor import pin
    from asyncopation.transaction.atomic import drive

    async with pin(ALIAS) as executor:
        await executor.begin()
        env.default.queue([(1,), (2,), (3,)])
        stream = executor.stream("SELECT 1", None, 1)
        await stream.__aenter__()
        await stream.__anext__()
        if close_fails:
            env.default.fail_next("stream_close", ValueError("stream close failed"))
        results: list[Any] = []

        async def run() -> None:
            results.append(await drive(catching_core(control_request(name)), executor))

        error = await raised_by(run())
        return Driven(results[0] if results else None, error, logged(env), stream.closed)

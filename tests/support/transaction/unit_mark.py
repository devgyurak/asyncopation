"""Scenarios of ``transaction.atomic.mark_for_rollback_on_error`` (ADR-0013 Decision 7, ADR-0011
Decision 1 amendment) over the gated recording drivers of ``execenv``. Every function only
observes and returns an outcome; the tests assert."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, cast

from asyncopation.connection.executor import current_executor, pin
from asyncopation.transaction import async_atomic
from asyncopation.transaction.atomic import mark_for_rollback_on_error
from tests.support.engine.runs import Interrupt
from tests.support.executors.fakes import ExecEnv
from tests.support.executors.ops import in_gather_child, raised_by

ALIAS = "default"
SELECT = "SELECT 1"


def _state() -> Any:
    """The ``async_atomic`` state of the current (pinned) executor of ``ALIAS``."""
    return cast(Any, current_executor(ALIAS)).transaction


def mark(using: str = ALIAS) -> Any:
    return mark_for_rollback_on_error(using)


@dataclass(frozen=True)
class MarkOutcome:
    propagated: BaseException | None
    """What left the ``with`` block (``None``: nothing)."""
    needs_rollback: bool | None
    """The block's state after it (``None``: no transaction state to read)."""
    rollback_exc: BaseException | None
    exit_error: str | None = None
    """What leaving the ``async_atomic`` block raised (ADR-0011 D3 after a mark)."""


def _raise_inside(error: BaseException | None, using: str = ALIAS) -> BaseException | None:
    """``with mark(using): raise error`` (``None``: the body succeeds); what propagated."""
    try:
        with mark(using):
            if error is not None:
                raise error
    except BaseException as exc:
        return exc
    return None


async def inside_a_block(
    env: ExecEnv, error: BaseException | None, mark_alias: str = ALIAS
) -> MarkOutcome:
    """Raise ``error`` in the mark of ``mark_alias`` inside ``async_atomic(ALIAS)``; the block's
    state, then leave the block."""
    exit_error: str | None = None
    propagated: BaseException | None = None
    needs_rollback = rollback_exc = None
    try:
        async with async_atomic(ALIAS):
            propagated = _raise_inside(error, mark_alias)
            state = _state()
            needs_rollback, rollback_exc = state.needs_rollback, state.rollback_exc
    except Exception as exc:
        exit_error = type(exc).__name__
    return MarkOutcome(propagated, needs_rollback, rollback_exc, exit_error)


async def inside_a_nested_block(env: ExecEnv, error: BaseException) -> MarkOutcome:
    """The mark in a savepoint block inside an outer block: the one state of the transaction."""
    exit_error: str | None = None
    propagated: BaseException | None = None
    needs_rollback = rollback_exc = None
    try:
        async with async_atomic(ALIAS), async_atomic(ALIAS):
            propagated = _raise_inside(error)
            state = _state()
            needs_rollback, rollback_exc = state.needs_rollback, state.rollback_exc
    except Exception as exc:
        exit_error = type(exc).__name__
    return MarkOutcome(propagated, needs_rollback, rollback_exc, exit_error)


async def outside_a_block(env: ExecEnv, error: BaseException) -> MarkOutcome:
    """No pinned executor: nothing to mark."""
    return MarkOutcome(_raise_inside(error), None, None)


async def inside_a_raw_pin(env: ExecEnv, error: BaseException) -> MarkOutcome:
    """A pinned executor without a block: its ``transaction`` stays ``None``."""
    async with pin(ALIAS) as executor:
        propagated = _raise_inside(error)
        state = executor.transaction
    return MarkOutcome(propagated, None if state is None else state.needs_rollback, None)


async def _query_in_mark() -> None:
    with mark():
        await current_executor(ALIAS).fetch_all(SELECT, None)


async def _fail_in_mark(error: BaseException) -> None:
    with mark():
        raise error


async def from_a_gather_child(env: ExecEnv, work: str) -> MarkOutcome:
    """A ``gather`` child of the owner task fails inside the mark: a query (refused with
    ``ConcurrentQueryError`` by the owner rule) or a plain error."""
    children: dict[str, Callable[[], Coroutine[Any, Any, None]]] = {
        "query": _query_in_mark,
        "error": lambda: _fail_in_mark(ValueError("child failed")),
    }
    env.default.queue([(1,)])
    exit_error: str | None = None
    propagated: BaseException | None = None
    needs_rollback = rollback_exc = None
    try:
        async with async_atomic(ALIAS):
            propagated = await raised_by(in_gather_child(children[work]()))
            state = _state()
            needs_rollback, rollback_exc = state.needs_rollback, state.rollback_exc
    except Exception as exc:
        exit_error = type(exc).__name__
    return MarkOutcome(propagated, needs_rollback, rollback_exc, exit_error)


BASE_EXCEPTIONS: dict[str, Callable[[], BaseException]] = {
    "cancelled": asyncio.CancelledError,
    "interrupt": lambda: Interrupt("interrupted"),
}


async def base_exception_inside_a_block(env: ExecEnv, name: str) -> MarkOutcome:
    """A ``BaseException`` leaves the mark inside a block; the block itself is left by it too."""
    error = BASE_EXCEPTIONS[name]()
    seen: list[tuple[bool, BaseException | None]] = []
    propagated: BaseException | None = None

    async def body() -> None:
        async with async_atomic(ALIAS):
            try:
                _raise_inside_unwrapped(error)
            finally:
                state = _state()
                seen.append((state.needs_rollback, state.rollback_exc))

    propagated = await raised_by(body())
    needs_rollback, rollback_exc = seen[0]
    return MarkOutcome(propagated, needs_rollback, rollback_exc)


def _raise_inside_unwrapped(error: BaseException) -> None:
    with mark():
        raise error


def is_sync_context_manager(value: Any) -> bool:
    """``value`` has ``__enter__`` / ``__exit__`` and no ``__aenter__`` (Django's shape)."""
    return (
        hasattr(value, "__enter__")
        and hasattr(value, "__exit__")
        and not hasattr(value, "__aenter__")
    )


def exported_names() -> list[str]:
    import asyncopation.transaction as package

    return list(package.__all__)

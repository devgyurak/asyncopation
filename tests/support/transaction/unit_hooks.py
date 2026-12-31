"""Callbacks and scenarios for the ``on_commit`` unit tests (ADR-0011 Decision 10)."""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from asyncopation.connection import registry
from asyncopation.connection.executor import current_executor
from asyncopation.transaction import async_atomic, on_commit
from tests.support.executors.fakes import ExecEnv
from tests.support.transaction.unit_script import raised_by

ALIAS = "default"
DJANGO_LOGGER = "django.db.backends.base"
RUN_NOW_MESSAGE = "Error calling %s in on_commit() (%s)."
AFTER_COMMIT_MESSAGE = "Error calling %s in on_commit() during transaction (%s)."
CALLABLE_MESSAGE = "on_commit()'s callback must be a callable."
HOOK_KINDS = ["sync", "async", "partial"]

NOT_CALLABLE: Any = 42
"""Typed ``Any`` so that the type checker lets the tests pass it where a callable is expected."""


class HookFailure(Exception):
    """What a failing hook raises."""


def noop() -> None:
    return None


def failing_hook() -> None:
    raise HookFailure("boom")


async def async_failing_hook() -> None:
    raise HookFailure("boom")


def cancelling_hook() -> None:
    raise asyncio.CancelledError()


def password_failing_hook(error: BaseException) -> Callable[[], Any]:
    """A callback that raises a marked password-function error."""

    async def hook() -> None:
        raise error

    return hook


async def _append_later(log: list[str], name: str) -> None:
    log.append(name)


def hook_of(kind: str, log: list[str], name: str) -> Callable[[], Any]:
    """A callback that appends ``name`` to ``log``: a sync function, an ``async def`` or a
    ``functools.partial`` that returns a coroutine."""

    def sync_hook() -> None:
        log.append(name)

    async def async_hook() -> None:
        log.append(name)

    return {
        "sync": sync_hook,
        "async": async_hook,
        "partial": functools.partial(_append_later, log, name),
    }[kind]


def registering_hook(log: list[str]) -> Callable[[], Any]:
    """A hook that itself calls ``on_commit`` (no block is open any more: it runs at once)."""

    async def hook() -> None:
        await on_commit(hook_of("sync", log, "inner"))
        log.append("outer")

    return hook


@dataclass
class Seen:
    pinned: bool | None = None
    in_flight: int | None = None
    released: list[bool] | None = None
    rows: Any = None


def observing_hook(env: ExecEnv, seen: Seen, *, query: bool = False) -> Callable[[], Any]:
    """A hook that records what it sees: the executor ``current_executor`` gives it, the in-flight
    count and whether the block's connection was returned; with ``query`` it also runs a query."""

    async def hook() -> None:
        seen.pinned = current_executor(ALIAS).pinned
        seen.in_flight = registry.in_flight(ALIAS)
        seen.released = env.default.released
        if query:
            seen.rows = await current_executor(ALIAS).fetch_all("SELECT 1", None)

    return hook


def on_commit_records(caplog: pytest.LogCaptureFixture) -> list[tuple[Any, ...]]:
    """``(logger, level, format, message, has exc_info)`` of every record of Django's logger."""
    return [
        (
            record.name,
            record.levelname,
            record.msg,
            record.getMessage(),
            record.exc_info is not None,
        )
        for record in caplog.records
        if record.name == DJANGO_LOGGER
    ]


def capture_django_logger(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.ERROR, logger=DJANGO_LOGGER)


async def ensure_driver_message(alias: str) -> str:
    """The message of the ``ImproperlyConfigured`` that ``ensure_driver(alias)`` raises."""
    from asyncopation.connection.lifecycle import ensure_driver

    return str(await raised_by(ensure_driver(alias)))


@dataclass(frozen=True)
class Registered:
    inside: list[str]
    after: list[str]
    error: BaseException | None


async def hooks_around_a_savepoint_rollback(log: list[str]) -> list[str]:
    """outer { hook a; inner { hook b; raise } caught; hook c }."""

    async def inner() -> None:
        async with async_atomic():
            await on_commit(hook_of("sync", log, "b"))
            raise ValueError("inner failed")

    async with async_atomic():
        await on_commit(hook_of("sync", log, "a"))
        await raised_by(inner())
        await on_commit(hook_of("sync", log, "c"))
    return list(log)


async def hooks_of_a_released_savepoint(log: list[str]) -> list[str]:
    """outer { inner { hook b } } - the savepoint is released, its hook is kept."""
    async with async_atomic(), async_atomic():
        await on_commit(hook_of("sync", log, "b"))
    return list(log)


async def on_commit_with_an_open_stream(env: ExecEnv, log: list[str]) -> Registered:
    """Inside a block, a pinned stream is open (the executor is busy) when ``on_commit`` runs."""
    async with async_atomic():
        env.default.queue([(1,), (2,)])
        async with current_executor(ALIAS).stream("SELECT 1", None, 1) as chunks:
            await chunks.__anext__()
            error = await raised_by(on_commit(hook_of("sync", log, "a")))
            inside = list(log)
    return Registered(inside, list(log), error)


async def block_with_hooks(
    *hooks: tuple[Callable[[], Any], bool], error: BaseException | None = None
) -> None:
    """One block that registers ``(func, robust)`` for each of ``hooks`` in order, then raises
    ``error`` when one is given."""
    async with async_atomic():
        for func, robust in hooks:
            await on_commit(func, robust=robust)
        if error is not None:
            raise error

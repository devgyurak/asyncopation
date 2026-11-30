"""``async_atomic`` and ``on_commit``: the I/O half of ADR-0011.

``AsyncAtomic`` pins a connection per block (``connection.executor.pin``), drives the sans-I/O
cores of ``transaction.core`` against the pinned executor's transaction-control passthroughs with
``drive`` (the transaction layer's own loop, ADR-0007 Decision 1 amendment: ``transaction`` sits
below ``engine``) and runs the commit hooks after the outermost block returned its connection
(ADR-0011 Decision 10).
"""

# Ported from django/db/transaction.py::atomic, Atomic @ 6.1.3
# Ported from django/db/backends/base/base.py::BaseDatabaseWrapper.on_commit, run_and_clear_commit_hooks @ 6.1.3
# Changes: async; `atomic()`'s callable `using` form kept, a non-coroutine function raises
# `TypeError`; each decorated call enters a fresh block; `on_commit` is awaitable and awaits an
# awaitable result; the hooks run after the pin has exited, only when the COMMIT returned (ADR-0011).

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from types import TracebackType
from typing import Any

from asyncopation.connection.executor import PinnedExecutor
from asyncopation.transaction.core import ControlCore

__all__ = ["AsyncAtomic", "async_atomic", "drive", "on_commit"]

logger = logging.getLogger("django.db.backends.base")
"""Django's logger name, so existing logging configuration applies (ADR-0011 Decision 10)."""


async def drive[T](core: ControlCore[T], executor: PinnedExecutor) -> T:
    """Serve ``core``'s control requests on ``executor`` with ``run_core``'s contract
    (ADR-0011 Decision 3): an ``Exception`` from a request is thrown into the core; a
    ``BaseException`` ends it with ``close()`` (an ``Exception`` from ``close()`` becomes a note on
    the original) and propagates. Open streams are closed before COMMIT, RELEASE SAVEPOINT and
    ROLLBACK TO SAVEPOINT."""
    raise NotImplementedError


class AsyncAtomic:
    """An ``async_atomic`` block: an async context manager and a decorator for coroutine functions.

    Holds only its arguments and the records of its open blocks, per task, so one instance may be
    shared by concurrent tasks and re-entered in one task (ADR-0011 Decision 5).
    """

    def __init__(self, using: str | None, savepoint: bool, durable: bool) -> None:
        raise NotImplementedError

    async def __aenter__(self) -> None:
        raise NotImplementedError

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        raise NotImplementedError

    def __call__[**P, R](self, func: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        """Decorate a coroutine function; anything else raises ``TypeError`` (D4)."""
        raise NotImplementedError


def async_atomic(
    using: str | Callable[..., Any] | None = None, savepoint: bool = True, durable: bool = False
) -> Any:
    """``django.db.transaction.atomic`` for async code (ADR-0011 Decision 1).

    ``async with async_atomic():`` or ``@async_atomic`` / ``@async_atomic(using=...)`` on a
    coroutine function. ``using=None`` is ``DEFAULT_DB_ALIAS``."""
    raise NotImplementedError


async def on_commit(
    func: Callable[[], Any], using: str | None = None, robust: bool = False
) -> None:
    """Run ``func`` after the current ``async_atomic`` transaction of ``using`` commits, or now
    when there is none (ADR-0011 Decision 10). Must be awaited; ``func`` may be sync or return an
    awaitable, which is awaited."""
    raise NotImplementedError

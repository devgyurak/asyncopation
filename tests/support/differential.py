"""Differential runner: evaluate the same QuerySet with the sync ORM and an async evaluator.

`build` must be a zero-argument callable returning a *fresh* QuerySet each call, so result
caches can never leak between the two sides. Each outcome carries the number of queries its side
ran, per alias (`tests.support.capture.counts`), so comparing two outcomes compares query counts
too (#9).
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from asgiref.sync import sync_to_async
from django.db import connections
from django.db.models import QuerySet

from tests.support.capture.counts import AsyncCounter, Counts, SyncCounter, thread_counted
from tests.support.evaluators import Evaluator
from tests.support.snapshot import Snapshot, snapshot_result

type QuerySetFactory = Callable[[], QuerySet[Any]]


@dataclass(frozen=True)
class Outcome:
    snapshot: Snapshot | None
    error: str | None
    queries: Counts
    """`((alias, number of queries), ...)` the evaluation ran, also when it raised."""

    @property
    def rows(self) -> tuple[Any, ...]:
        """Rows of a list result (empty for errors and single results)."""
        return self.snapshot[1] if self.snapshot and self.snapshot[0] == "list" else ()


@dataclass(frozen=True)
class DifferentialResult:
    sync_outcome: Outcome
    async_outcome: Outcome


def error_name(exc: BaseException) -> str:
    return f"{type(exc).__module__}.{type(exc).__qualname__}"


async def run_sync(build: QuerySetFactory, evaluator: Evaluator) -> Outcome:
    def evaluate() -> Outcome:
        try:
            with SyncCounter() as counter:
                try:
                    snapshot, error = snapshot_result(evaluator.sync(build())), None
                except Exception as exc:
                    snapshot, error = None, error_name(exc)
            return Outcome(snapshot, error, counter.counts)
        finally:
            # Close the worker thread's connection; otherwise dropping the test DB hangs.
            connections.close_all()

    return await sync_to_async(evaluate)()


async def run_async(build: QuerySetFactory, evaluator: Evaluator) -> Outcome:
    """Asyncopation is counted in this task; Django core async (`counted_in_thread`) in the
    worker thread it runs the sync ORM in."""
    return await outcome_of(
        lambda: evaluator.async_(build()), in_thread=evaluator.counted_in_thread
    )


async def outcome_of(run: Callable[[], Awaitable[Any]], *, in_thread: bool = False) -> Outcome:
    """The outcome of `await run()`, counted in this task (inside a `gather` child: that child
    only) or, `in_thread`, in Django's thread-sensitive worker thread."""
    counting = thread_counted() if in_thread else _in_task()
    async with counting as counter:
        try:
            snapshot, error = snapshot_result(await run()), None
        except Exception as exc:
            snapshot, error = None, error_name(exc)
    return Outcome(snapshot, error, counter.counts)


@contextlib.asynccontextmanager
async def _in_task() -> AsyncGenerator[AsyncCounter]:
    with AsyncCounter() as counter:
        yield counter


async def run_differential(build: QuerySetFactory, evaluator: Evaluator) -> DifferentialResult:
    sync_outcome = await run_sync(build, evaluator)
    async_outcome = await run_async(build, evaluator)
    return DifferentialResult(sync_outcome, async_outcome)

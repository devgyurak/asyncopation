"""Differential runs of QuerySets that emit a deprecation warning.

The test suite turns warnings into errors (`filterwarnings = error`), so a deprecated call such as
`values_list(flat=True)` without a field (Django 6.1, `RemovedInDjango2028Warning`) fails while
the QuerySet is built, on both sides. `differential_allowing_warnings` runs each side with its
warnings recorded instead of raised - the build, `aq()` and the evaluation alike - so a test can
check that both sides warn alike and return the same rows.
"""

from __future__ import annotations

import warnings
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from django.db.models import QuerySet

from tests.support.differential import (
    DifferentialResult,
    QuerySetFactory,
    run_async,
    run_sync,
)
from tests.support.evaluators import ASYNCOPATION, Evaluator

type Caught = tuple[tuple[str, str], ...]  # (category name, message) per warning, in order

FLAT_WITHOUT_FIELD = (
    "RemovedInDjango2028Warning",
    "Calling values_list() with no field name and flat=True is deprecated. Pass an explicit "
    "field name instead, like 'pk'.",
)
NO_ARGUMENTS = (
    "RemovedInDjango2028Warning",
    "Calling select_related() with no arguments is deprecated. Specify the fields to fetch "
    "instead.",
)
# The error name a differential outcome carries when a deprecated call fails (warnings are errors).
DEPRECATION = "django.utils.deprecation.RemovedInDjango2028Warning"
_DEPRECATIONS = (DeprecationWarning, PendingDeprecationWarning)


@dataclass(frozen=True)
class WarnedDifferential:
    sync_warnings: Caught
    async_warnings: Caught
    result: DifferentialResult


@contextmanager
def recording(sink: list[tuple[str, str]]) -> Generator[None]:
    """Record the deprecation warnings raised in the block into `sink` instead of raising them,
    also when the block raises. Other categories are dropped: the filters are process-wide, so a
    stray warning of another thread (a `ResourceWarning` of the loop) must not land in one side."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            yield
        finally:
            sink.extend(
                (w.category.__name__, str(w.message))
                for w in caught
                if issubclass(w.category, _DEPRECATIONS)
            )


def _recorded_build(build: QuerySetFactory, sink: list[tuple[str, str]]) -> QuerySetFactory:
    def recorded() -> QuerySet[Any]:
        with recording(sink):
            return build()

    return recorded


def _recorded_evaluator(evaluator: Evaluator, sink: list[tuple[str, str]]) -> Evaluator:
    def sync(qs: QuerySet[Any]) -> Any:
        with recording(sink):
            return evaluator.sync(qs)

    async def async_(qs: QuerySet[Any]) -> Any:
        with recording(sink):
            return await evaluator.async_(qs)

    return Evaluator(evaluator.name, sync, async_)


async def differential_allowing_warnings(
    build: QuerySetFactory, op: str = "list"
) -> WarnedDifferential:
    """Sync ORM against `aq()`, each side run with its warnings recorded rather than raised.

    The sync side records `build()` and the sync evaluation (in the worker thread of
    `run_sync`); the async side records `build()`, `aq(qs)` and the awaited evaluation. Warning
    filters are process-wide, so nothing else may run concurrently (tests run one at a time).
    """
    sync_caught: list[tuple[str, str]] = []
    async_caught: list[tuple[str, str]] = []
    evaluator = ASYNCOPATION[op]
    sync_outcome = await run_sync(
        _recorded_build(build, sync_caught), _recorded_evaluator(evaluator, sync_caught)
    )
    async_outcome = await run_async(
        _recorded_build(build, async_caught), _recorded_evaluator(evaluator, async_caught)
    )
    return WarnedDifferential(
        tuple(sync_caught), tuple(async_caught), DifferentialResult(sync_outcome, async_outcome)
    )


def build_recording(build: Callable[[], Any]) -> tuple[Any, Caught]:
    """`build()` with its warnings recorded: (its result, the warnings) - for unit tests."""
    sink: list[tuple[str, str]] = []
    result = _recorded_build(build, sink)()
    return result, tuple(sink)

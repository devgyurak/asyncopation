"""Differential runs of QuerySets that emit a deprecation warning.

The test suite turns warnings into errors (`filterwarnings = error`), so a deprecated call such as
`values_list(flat=True)` without a field (Django 6.1, `RemovedInDjango2028Warning`) fails while
the QuerySet is built, on both sides. `differential_allowing_warnings` runs each side with its
warnings recorded instead of raised - the build, `aq()` and the evaluation alike - so a test can
check that both sides warn alike and return the same rows.

`build_locations` / `evaluation_locations` record where each deprecation warning points (its
file), for the tests that pin the location a warning raised through `aq()` / `Model.aobjects`
reports (#81, accepted in ADR-0006 Decision 2).
"""

from __future__ import annotations

import dataclasses
import warnings
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asgiref.sync import sync_to_async
from django.db import connections
from django.db.models import QuerySet

from tests.support.differential import (
    DifferentialResult,
    QuerySetFactory,
    run_async,
    run_sync,
)
from tests.support.evaluators import ASYNCOPATION, Evaluator

type Caught = tuple[tuple[str, str], ...]  # (category name, message) per warning, in order
# (category name, file the warning points at) per warning, in order; a file inside the repository
# is relative to its root (`src/asyncopation/query/queryset.py`), any other is left as it is.
type Located = tuple[tuple[str, str], ...]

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
_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class WarnedDifferential:
    sync_warnings: Caught
    async_warnings: Caught
    result: DifferentialResult


@contextmanager
def _deprecations(sink: list[warnings.WarningMessage]) -> Generator[None]:
    """Record the deprecation warnings raised in the block into `sink` instead of raising them,
    also when the block raises. Other categories are dropped: the filters are process-wide, so a
    stray warning of another thread (a `ResourceWarning` of the loop) must not land in one side."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            yield
        finally:
            sink.extend(w for w in caught if issubclass(w.category, _DEPRECATIONS))


@contextmanager
def recording(sink: list[tuple[str, str]]) -> Generator[None]:
    """Record the deprecation warnings raised in the block into `sink` as (category name,
    message) instead of raising them (see `_deprecations`)."""
    caught: list[warnings.WarningMessage] = []
    try:
        with _deprecations(caught):
            yield
    finally:
        sink.extend((w.category.__name__, str(w.message)) for w in caught)


def categories(caught: Caught) -> tuple[str, ...]:
    """The category names of recorded warnings, in order."""
    return tuple(category for category, _message in caught)


def repository_path(filename: str) -> str:
    """`filename` relative to the repository root when it lies inside it, otherwise unchanged."""
    path = Path(filename).resolve()
    return path.relative_to(_ROOT).as_posix() if path.is_relative_to(_ROOT) else filename


def _located(caught: list[warnings.WarningMessage]) -> Located:
    return tuple((w.category.__name__, repository_path(w.filename)) for w in caught)


def build_locations(build: Callable[[], Any]) -> Located:
    """Where the deprecation warnings of `build()` point: (category name, file) per warning. An
    exception of `build()` propagates and its warnings are not returned."""
    caught: list[warnings.WarningMessage] = []
    with _deprecations(caught):
        build()
    return _located(caught)


def build_lines(build: Callable[[], Any]) -> tuple[tuple[str, int], ...]:
    """Where the deprecation warnings of `build()` point, to the line: (file, line) per warning.
    For comparing two call sites, never for pinning a line number."""
    caught: list[warnings.WarningMessage] = []
    with _deprecations(caught):
        build()
    return tuple((repository_path(w.filename), w.lineno) for w in caught)


async def evaluation_recording(evaluate: Callable[[], Awaitable[Any]]) -> tuple[Any, Caught]:
    """`await evaluate()` with its deprecation warnings recorded: (its result, the warnings)."""
    sink: list[tuple[str, str]] = []
    with recording(sink):
        result = await evaluate()
    return result, tuple(sink)


async def evaluation_locations(evaluate: Callable[[], Awaitable[Any]]) -> Located:
    """Where the deprecation warnings of `await evaluate()` point: (category name, file) per
    warning. An exception propagates and its warnings are not returned. Warning filters are
    process-wide, so nothing else may run concurrently."""
    caught: list[warnings.WarningMessage] = []
    with _deprecations(caught):
        await evaluate()
    return _located(caught)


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

    return dataclasses.replace(evaluator, sync=sync, async_=async_)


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


async def sync_evaluation_locations(evaluate: Callable[[], Any]) -> Located:
    """Where the deprecation warnings of the sync ORM's `evaluate()` point, run in a worker thread
    as `run_sync` does (its connection is closed afterwards, or dropping the test DB hangs)."""

    def run() -> Located:
        try:
            return build_locations(evaluate)
        finally:
            connections.close_all()

    return await sync_to_async(run)()


class SelectEverythingQuerySet(QuerySet[Any]):
    """A user-defined chaining method that makes the deprecated call itself: its own frame is the
    first one outside Django, on the plain path and through `aq()` alike."""

    def everything(self) -> QuerySet[Any]:
        return self.select_related()

"""The fetch cores three ways (ADR-0007 and ADR-0010 Validation): Django's own
``descriptor.fetch_one(instance)`` / ``fetch_many(instances)``, our ``fetch_one_core`` /
``fetch_many_core`` on the sync runner, and the same cores on ``run_scopeless_core``. Each side
loads its own parents with the sync ORM in ``FETCH_PEERS``, runs the load, and is compared by the
parents' state (``afetch_differential.state_of``: snapshots with every cached relation, the modes
and peers of the loaded objects, under Decision 3's ``FETCH_RAISE_PEERS`` name on Django's side),
the error (type and message), the statements and the query counts (#9)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NamedTuple

import pytest
from django.db.models import FETCH_PEERS  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation._django import fetch
from asyncopation.engine.runner import Core, run_scopeless_core
from asyncopation.fetch import forward, reverse
from harness.catalog.models import Author, AuthorProfile, Book, Place, Restaurant, Review
from tests.support.afetch_differential import (
    ALIAS,
    Statements,
    async_statements,
    error_of,
    state_of,
    sync_statements,
)
from tests.support.capture.counts import AsyncCounter, Counts, SyncCounter
from tests.support.seeded import in_sync
from tests.support.sync_runner import run_core_sync


@dataclass(frozen=True)
class FetchCase:
    build: Callable[[], Any]  # a QuerySet, evaluated in FETCH_PEERS
    name: str
    path: str  # "one": fetch_one of the instance at `index`; "many": fetch_many of all of them
    index: int = 0


CASES: dict[str, FetchCase] = {
    "book-author-one": FetchCase(lambda: Book.objects.order_by("pk")[:4], "author", "one"),
    "book-author-many": FetchCase(lambda: Book.objects.order_by("pk")[:6], "author", "many"),
    "review-dangling-book-one": FetchCase(
        lambda: Review.objects.order_by("pk"), "book", "one", index=1
    ),
    "review-dangling-book-many": FetchCase(lambda: Review.objects.order_by("pk"), "book", "many"),
    "profile-author-one": FetchCase(lambda: AuthorProfile.objects.order_by("pk"), "author", "one"),
    "profile-author-many": FetchCase(
        lambda: AuthorProfile.objects.order_by("pk"), "author", "many"
    ),
    "restaurant-place-ptr-one": FetchCase(
        lambda: Restaurant.objects.order_by("pk"), "place_ptr", "one"
    ),
    "restaurant-deferred-place-ptr-one": FetchCase(
        lambda: Restaurant.objects.defer("name").order_by("pk"), "place_ptr", "one"
    ),
    "restaurant-place-ptr-many": FetchCase(
        lambda: Restaurant.objects.order_by("pk"), "place_ptr", "many"
    ),
    "author-profile-one": FetchCase(lambda: Author.objects.order_by("pk")[:4], "profile", "one"),
    "author-missing-profile-one": FetchCase(
        lambda: Author.objects.order_by("pk")[:4], "profile", "one", index=1
    ),
    "author-profile-many": FetchCase(lambda: Author.objects.order_by("pk")[:6], "profile", "many"),
    "place-restaurant-many": FetchCase(lambda: Place.objects.order_by("pk"), "restaurant", "many"),
}
# Statements Django runs for each case: none for the MTI parent `fetch_one` builds from the child's
# columns, one query otherwise, so a run where every side queried nothing cannot pass as equal.
EXPECTED_STATEMENTS = {name: 0 if name == "restaurant-place-ptr-one" else 1 for name in CASES}
CASE_NAMES = [pytest.param(name, id=name) for name in CASES]
# (case, runner): every case on the sync runner and on the async one.
CASE_RUNNERS = [
    pytest.param(name, runner, id=f"{name}-{runner}")
    for name in CASES
    for runner in ("sync", "async")
]
_CORES = {fetch.Kind.FORWARD: forward, fetch.Kind.REVERSE: reverse}


@dataclass(frozen=True)
class FetchTrio:
    django: Any
    sync_runner: Any
    async_runner: Any
    django_statements: Statements
    sync_statements: Statements
    async_statements: Statements
    # (#9) per alias, around the load only: Django's `CaptureQueriesContext` / `capture_queries`
    django_queries: Counts
    sync_queries: Counts
    async_queries: Counts


def _load(case: FetchCase) -> list[Any]:
    return list(case.build().fetch_mode(FETCH_PEERS))


def _django_load(case: FetchCase, instances: list[Any]) -> None:
    descriptor = getattr(type(instances[0]), case.name)
    if case.path == "one":
        descriptor.fetch_one(instances[case.index])
    else:
        descriptor.fetch_many(instances)


def _core(case: FetchCase, instances: list[Any]) -> Core[Any]:
    fetcher = fetch.resolve(instances[0], case.name)
    cores = _CORES[fetcher.kind]
    if case.path == "one":
        return cores.fetch_one_core(fetcher, instances[case.index])
    return cores.fetch_many_core(fetcher, fetch.missing_instances(fetcher, instances))


def _error_of(run: Callable[[], Any]) -> Any:
    """The error ``run()`` raised (type and message), None if none: caches left by a failed load
    compare too."""
    try:
        run()
    except Exception as exc:
        return error_of(exc)
    return None


class SideRun(NamedTuple):
    outcome: Any  # (error, the parents' state after the load)
    statements: Statements
    queries: Counts


def _django_side(name: str) -> SideRun:
    case = CASES[name]
    instances = _load(case)
    with SyncCounter() as counter, sync_statements() as log:
        error = _error_of(lambda: _django_load(case, instances))
    # the state is read outside the counted window (as in `afetch_differential`)
    return SideRun((error, state_of(instances, django=True)), log, counter.counts)


def _sync_runner_side(name: str) -> SideRun:
    case = CASES[name]
    instances = _load(case)
    with SyncCounter() as counter, sync_statements() as log:
        error = _error_of(lambda: run_core_sync(_core(case, instances), ALIAS))
    return SideRun((error, state_of(instances, django=False)), log, counter.counts)


async def _async_side(name: str) -> SideRun:
    case = CASES[name]
    instances = await in_sync(lambda: _load(case))
    error = None
    with AsyncCounter() as counter, async_statements() as log:
        try:
            await run_scopeless_core(_core(case, instances))
        except Exception as exc:
            error = error_of(exc)
    return SideRun((error, state_of(instances, django=False)), log, counter.counts)


def runner_side(trio: FetchTrio, runner: str) -> SideRun:
    """The outcome, statements and query counts of ``runner`` (``"sync"`` or ``"async"``)."""
    if runner == "sync":
        return SideRun(trio.sync_runner, trio.sync_statements, trio.sync_queries)
    return SideRun(trio.async_runner, trio.async_statements, trio.async_queries)


async def fetch_trio(name: str) -> FetchTrio:
    django, django_log, django_queries = await in_sync(lambda: _django_side(name))
    sync_runner, sync_log, sync_queries = await in_sync(lambda: _sync_runner_side(name))
    async_runner, async_log, async_queries = await _async_side(name)
    return FetchTrio(
        django,
        sync_runner,
        async_runner,
        django_log,
        sync_log,
        async_log,
        django_queries,
        sync_queries,
        async_queries,
    )

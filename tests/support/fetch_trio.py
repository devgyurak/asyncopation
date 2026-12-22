"""The fetch cores three ways (ADR-0007 and ADR-0010 Validation): Django's own
``descriptor.fetch_one(instance)`` / ``fetch_many(instances)``, our ``fetch_one_core`` /
``fetch_many_core`` on the sync runner, and the same cores on ``run_scopeless_core``: the relation
fetchers and the deferred-field fetcher (``DeferredAttribute``, whose ``fetch_many`` gets every
instance; the sync runner answers its ``BatchSize`` with Django's ``bulk_batch_size``, which a case
can make smaller than the id list on every side). Each side
loads its own parents with the sync ORM in ``FETCH_PEERS``, runs the load (a case can point one
parent at a pk with no row first), and is compared by the
parents' state (``afetch_differential.state_of``: snapshots with every cached relation, the modes
and peers of the loaded objects, under Decision 3's ``FETCH_RAISE_PEERS`` name on Django's side),
the error (type and message), the statements and the query counts (#9)."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NamedTuple
from unittest import mock

import pytest
from django.db import connections
from django.db.models import FETCH_PEERS  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation._django import fetch
from asyncopation._django import query as dq
from asyncopation.engine.runner import Core, run_scopeless_core
from asyncopation.fetch import field, forward, generic, reverse
from harness.catalog.models import (
    Author,
    AuthorProfile,
    Book,
    BookEdition,
    Place,
    Restaurant,
    Review,
)
from harness.seed import MISSING_BOOK_ID
from tests.support.afetch_differential import (
    ALIAS,
    Statements,
    async_statements,
    error_of,
    six_comments,
    state_of,
    sync_statements,
)
from tests.support.capture.counts import AsyncCounter, Counts, SyncCounter
from tests.support.related_managers import isolated_content_type_cache
from tests.support.seeded import in_sync
from tests.support.sync_runner import run_core_sync


@dataclass(frozen=True)
class FetchCase:
    build: Callable[[], Any]  # a QuerySet, evaluated in FETCH_PEERS
    name: str
    path: str  # "one": fetch_one of the instance at `index`; "many": fetch_many of all of them
    index: int = 0
    vanished: int | None = None  # the parent pointed at a pk with no row before the load
    batch_size: int | None = None  # `bulk_batch_size` answered with this on every side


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
    # deferred fields (#15, PR 4)
    "book-title-one": FetchCase(lambda: Book.objects.only("id").order_by("pk")[:4], "title", "one"),
    "book-title-many": FetchCase(
        lambda: Book.objects.only("id").order_by("pk")[:6], "title", "many"
    ),
    "book-title-many-batched": FetchCase(
        lambda: Book.objects.only("id").order_by("pk")[:6], "title", "many", batch_size=2
    ),
    "vanished-book-title-one": FetchCase(
        lambda: Book.objects.only("id").order_by("pk")[:4], "title", "one", vanished=0
    ),
    "vanished-peer-book-title-many": FetchCase(
        lambda: Book.objects.only("id").order_by("pk")[:4], "title", "many", vanished=1
    ),
    "book-author-id-one": FetchCase(
        lambda: Book.objects.only("id").order_by("pk")[:4], "author_id", "one"
    ),
    "restaurant-name-one": FetchCase(
        lambda: Restaurant.objects.only("serves_pizza").order_by("pk"), "name", "one"
    ),
    "restaurant-owner-id-many": FetchCase(
        lambda: Restaurant.objects.only("serves_pizza").order_by("pk"), "owner_id", "many"
    ),
    "edition-released-many": FetchCase(
        lambda: BookEdition.objects.only("isbn").order_by("pk")[:6], "released", "many"
    ),
    "edition-released-one": FetchCase(
        lambda: BookEdition.objects.only("isbn").order_by("pk")[:6], "released", "one", index=2
    ),
    # generic foreign keys (#15, PR 5), on a cold ContentType cache
    "comment-target-one": FetchCase(six_comments(), "target", "one"),
    "comment-target-many": FetchCase(six_comments(), "target", "many"),
}
# Statements Django runs for each case (more for a generic foreign key): none for the MTI parent `fetch_one` builds from the child's
# columns, one per batch for six ids in batches of two, one query otherwise, so a run where every
# side queried nothing cannot pass as equal.
EXPECTED_STATEMENTS = {name: 1 for name in CASES} | {
    "restaurant-place-ptr-one": 0,
    "book-title-many-batched": 3,
    "comment-target-one": 2,  # the ContentType, then the target
    "comment-target-many": 4,  # the same for each of two content types
}
CASE_NAMES = [pytest.param(name, id=name) for name in CASES]
# (case, runner): every case on the sync runner and on the async one.
CASE_RUNNERS = [
    pytest.param(name, runner, id=f"{name}-{runner}")
    for name in CASES
    for runner in ("sync", "async")
]
_CORES = {
    fetch.Kind.FORWARD: forward,
    fetch.Kind.REVERSE: reverse,
    fetch.Kind.GENERIC: generic,
    fetch.Kind.FIELD: field,
}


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
    instances = list(case.build().fetch_mode(FETCH_PEERS))
    if case.vanished is not None:  # as if its row was deleted after the evaluation
        instances[case.vanished].pk = MISSING_BOOK_ID
    return instances


def _batch_size(case: FetchCase, *, django: bool) -> contextlib.AbstractContextManager[Any]:
    """``bulk_batch_size`` answering ``case.batch_size``: Django's ``ops`` of this thread's
    connection (Django and the sync runner), or the ``BatchSize`` answer of the async runner."""
    if case.batch_size is None:
        return contextlib.nullcontext()
    if django:
        ops = connections[ALIAS].ops
        return mock.patch.object(ops, "bulk_batch_size", return_value=case.batch_size)
    return mock.patch.object(dq, "bulk_batch_size", return_value=case.batch_size)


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
    if fetcher.kind is fetch.Kind.FIELD:  # Django's `DeferredAttribute.fetch_many` gets them all
        return field.fetch_many_core(fetcher, instances)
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
    with _batch_size(case, django=True), SyncCounter() as counter, sync_statements() as log:
        error = _error_of(lambda: _django_load(case, instances))
    # the state is read outside the counted window (as in `afetch_differential`)
    return SideRun((error, state_of(instances, django=True)), log, counter.counts)


def _sync_runner_side(name: str) -> SideRun:
    case = CASES[name]
    instances = _load(case)
    with _batch_size(case, django=True), SyncCounter() as counter, sync_statements() as log:
        error = _error_of(lambda: run_core_sync(_core(case, instances), ALIAS))
    return SideRun((error, state_of(instances, django=False)), log, counter.counts)


async def _async_side(name: str) -> SideRun:
    case = CASES[name]
    instances = await in_sync(lambda: _load(case))
    error = None
    with _batch_size(case, django=False), AsyncCounter() as counter, async_statements() as log:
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
    with isolated_content_type_cache():
        django, django_log, django_queries = await in_sync(lambda: _django_side(name))
    with isolated_content_type_cache():
        sync_runner, sync_log, sync_queries = await in_sync(lambda: _sync_runner_side(name))
    with isolated_content_type_cache():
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

"""One level of the prefetch core three ways (ADR-0007 and ADR-0010 Validation): Django's own
``prefetch_related_objects(instances, name)``, ``prefetch_core`` on the sync runner and the
same core on ``run_scopeless_core``. Each side loads its own instances with the sync ORM, prefetches
them, and is compared by the instances' snapshots (fields and relation caches), the
``_prefetched_objects_cache`` they were given, the fetch modes and peers of the loaded objects,
the error (type and message), the statements (SQL and parameters) that reached the database and
the query counts per alias (#9: Django's `CaptureQueriesContext` / `capture_queries`, which also see
what `execute_wrapper` and the observer's statement list leave out, such as a BEGIN)."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple

import pytest
from django.db import connections
from django.db.models import FETCH_PEERS, prefetch_related_objects  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation.engine.prefetch import prefetch_core
from asyncopation.engine.runner import run_scopeless_core
from harness.catalog.models import (
    Author,
    AuthorProfile,
    Book,
    Category,
    Comment,
    Place,
    Restaurant,
    Review,
)
from harness.seed import (
    N_AUTHORS,
    N_BOOKS,
    N_CATEGORIES,
    N_PLACES,
    N_RESTAURANTS,
    N_REVIEWS,
)
from tests.support.capture.counts import (
    AsyncCounter,
    Counts,
    SyncCounter,
    counted_async,
    counted_sync,
)
from tests.support.related_managers import isolated_content_type_cache
from tests.support.seeded import in_sync
from tests.support.snapshot import snapshot, snapshot_row
from tests.support.sync_runner import run_core_sync

ALIAS = "default"
type Statements = list[tuple[str, tuple[Any, ...]]]
type Build = Callable[[], list[Any]]


def _partly_cached_books() -> list[Any]:
    """Books whose first three have their author cached by `select_related`."""
    cached = list(Book.objects.select_related("author").order_by("pk")[:3])
    return cached + list(Book.objects.order_by("pk")[3:])


def _books_with_a_dangling_author() -> list[Any]:
    """Books whose second points at an author that does not exist (set on the instance only)."""
    books = list(Book.objects.order_by("pk")[:4])
    books[1].author_id = 10**9
    return books


def _comments() -> list[Any]:
    """Every comment (on books, then on authors), the first without a target row and the second
    without a content type (set on the instances only)."""
    comments = list(Comment.objects.order_by("pk"))
    comments[0].object_id = 10**9
    # The fixture sets a non-nullable FK to None on the instance only, to simulate a missing content type.
    comments[1].content_type_id = None  # ty: ignore[invalid-assignment]
    return comments


# name -> (instances, lookup)
CASES: dict[str, tuple[Build, str]] = {
    "book-author": (lambda: list(Book.objects.order_by("pk")), "author"),
    "book-author-fetch-peers": (
        lambda: list(Book.objects.order_by("pk").fetch_mode(FETCH_PEERS)),  # ty: ignore[missing-attribute] - missing from django-types
        "author",
    ),
    "book-author-fetch-raise-peers": (
        lambda: list(Book.objects.order_by("pk").fetch_mode(FETCH_RAISE_PEERS)),  # ty: ignore[missing-attribute] - missing from django-types
        "author",
    ),
    "author-nullable-publisher": (lambda: list(Author.objects.order_by("pk")), "publisher"),
    "category-self-fk": (lambda: list(Category.objects.order_by("pk")), "parent"),
    "restaurant-inherited-fk": (lambda: list(Restaurant.objects.order_by("pk")), "owner"),
    "partly-cached": (_partly_cached_books, "author"),
    "dangling-author": (_books_with_a_dangling_author, "author"),
    "review-dangling-book": (lambda: list(Review.objects.order_by("pk")), "book"),
    # one-to-ones (#15, PR 3): their `get_prefetch_querysets` is ported split before evaluation
    "profile-author": (lambda: list(AuthorProfile.objects.order_by("pk")), "author"),
    "restaurant-place-ptr": (lambda: list(Restaurant.objects.order_by("pk")), "place_ptr"),
    "author-profile": (lambda: list(Author.objects.order_by("pk")), "profile"),
    "place-restaurant": (lambda: list(Place.objects.order_by("pk")), "restaurant"),
    # a generic foreign key (#15, PR 5), on a cold ContentType cache
    "comment-target": (_comments, "target"),
    "no-instance": (lambda: [], "author"),
    "unknown-name": (lambda: list(Book.objects.order_by("pk")[:2]), "nothing"),
    "not-a-relation": (lambda: list(Book.objects.order_by("pk")[:2]), "title"),
}
CASE_NAMES = [pytest.param(name, id=name) for name in CASES]
# Cases Django rejects before any I/O; every other case returns a state.
FAILING_CASES = frozenset({"unknown-name", "not-a-relation"})
# Statements Django runs for each case: none for an empty list or a rejected lookup, one query for
# the relation otherwise (so a run where every side queried nothing cannot pass as equal).
EXPECTED_STATEMENTS = {
    name: 0 if name in FAILING_CASES | {"no-instance"} else 1 for name in CASES
} | {
    "comment-target": 4  # a ContentType and a target query for each of two content types
}


# Instances whose relation cache holds the prefetched lookup (an object or None) after Django's
# `prefetch_related_objects`, per case that succeeds: a state that does not describe the
# instances (a constant, an empty tuple) cannot match these counts.
EXPECTED_CACHED = {
    "book-author": N_BOOKS,
    "book-author-fetch-peers": N_BOOKS,
    "book-author-fetch-raise-peers": N_BOOKS,
    "author-nullable-publisher": N_AUTHORS,  # a NULL publisher is cached as None
    "category-self-fk": N_CATEGORIES,  # roots cache a None parent
    "restaurant-inherited-fk": N_RESTAURANTS,
    "partly-cached": N_BOOKS,
    "dangling-author": 4,  # the slice of four; the dangling one caches None
    "review-dangling-book": N_REVIEWS,  # the two dangling reviews cache None
    "profile-author": N_AUTHORS // 2,  # every profile's author
    "restaurant-place-ptr": N_RESTAURANTS,
    "author-profile": N_AUTHORS,  # an author without a profile caches None
    "place-restaurant": N_PLACES,  # a place that is not a restaurant caches None
    "comment-target": N_BOOKS + N_AUTHORS,
    "no-instance": 0,
}
# Of those, the instances whose relation is cached as None, for the cases where some are: a
# dangling key or a missing reverse one-to-one, not only "every instance cached something".
EXPECTED_NONE = {
    "review-dangling-book": 2,
    "author-profile": N_AUTHORS - N_AUTHORS // 2,
    "place-restaurant": N_PLACES - N_RESTAURANTS,
    "comment-target": 2,  # the missing row and the missing content type
}
# every case Django does not reject: one without an `EXPECTED_CACHED` entry fails with a KeyError
SUCCEEDING_CASES = [pytest.param(name, id=name) for name in CASES if name not in FAILING_CASES]


def cached_relation_count(name: str, outcome: Any) -> int | None:
    """How many instances in the state `outcome` cache the case's lookup (None for an error)."""
    if outcome_kind(outcome) == "error":
        return None
    lookup = CASES[name][1]
    rows = outcome[0]
    return sum(1 for _snapshot, _prefetched, cached in rows if lookup in dict(cached))


def cached_none_count(name: str, outcome: Any) -> int | None:
    """How many instances in the state `outcome` cache None for the case's lookup."""
    if outcome_kind(outcome) == "error":
        return None
    lookup = CASES[name][1]
    rows = outcome[0]
    return sum(1 for _snapshot, _prefetched, cached in rows if dict(cached).get(lookup, 0) is None)


def outcome_kind(outcome: Any) -> str:
    """`"error"` for a failed prefetch, `"state"` for the loaded instances' state."""
    return "error" if isinstance(outcome, tuple) and outcome[:1] == ("error",) else "state"


def expected_kind(name: str) -> str:
    return "error" if name in FAILING_CASES else "state"


def _loaded(obj: Any) -> tuple[str, int | None]:
    peers = getattr(obj._state, "peers", None)
    return type(obj._state.fetch_mode).__name__, None if peers is None else len(peers)


def _related(instances: list[Any]) -> list[tuple[int, str, Any]]:
    return [
        (index, name, related)
        for index, obj in enumerate(instances)
        for name, related in sorted(obj._state.fields_cache.items())
        if related is not None
    ]


def _sharing(instances: list[Any]) -> tuple[tuple[int, str, int], ...]:
    """For each cached related object: the index of the first instance that holds the very same
    object (the books of one author share one Author, as in Django)."""
    first: dict[int, int] = {}
    return tuple(
        (index, name, first.setdefault(id(related), index))
        for index, name, related in _related(instances)
    )


def _peers_lists(instances: list[Any]) -> int:
    """How many distinct peers lists the cached related objects hold (one per evaluation)."""
    return len(
        {
            id(related._state.peers)
            for _, _, related in _related(instances)
            if getattr(related._state, "peers", None) is not None
        }
    )


def state_of(instances: list[Any]) -> tuple[Any, ...]:
    """Snapshots, the prepared flag and the (mode, peers) of every cached related object, which
    instances share one, and how many peers lists they hold."""
    return (
        tuple(
            (
                snapshot(obj),
                getattr(obj, "_prefetched_objects_cache", None),
                tuple(
                    (name, None if related is None else _loaded(related))
                    for name, related in sorted(obj._state.fields_cache.items())
                ),
            )
            for obj in instances
        ),
        _sharing(instances),
        _peers_lists(instances),
    )


def _error_of(run: Callable[[], Any]) -> Any:
    """The error ``run()`` raised (type and message), None if none."""
    try:
        run()
    except Exception as exc:
        return ("error", type(exc).__name__, str(exc))
    return None


def _values(params: Any) -> tuple[Any, ...]:
    return tuple(params.items()) if isinstance(params, Mapping) else tuple(params or ())


@contextlib.contextmanager
def _sync_statements() -> Generator[Statements]:
    log: Statements = []

    def record(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        log.append((sql, _values(params)))
        return execute(sql, params, many, context)

    connection = connections[ALIAS]
    # A new connection's own statements (MySQL: the server data, the isolation level) are not part
    # of what is compared.
    connection.ensure_connection()
    connection.get_database_version()
    with connection.execute_wrapper(record):
        yield log


@contextlib.contextmanager
def _async_statements() -> Generator[Statements]:
    import asyncopation

    log: Statements = []

    def record(event: Any) -> None:
        if event.name == "query_finished":
            log.append((event.sql, _values(event.params)))

    with asyncopation.observe(record, params=True):
        yield log


@dataclass(frozen=True)
class PrefetchTrio:
    django: Any
    sync_runner: Any
    async_runner: Any
    django_statements: Statements = field(default_factory=list)
    sync_statements: Statements = field(default_factory=list)
    async_statements: Statements = field(default_factory=list)
    queries: tuple[Counts, Counts, Counts] = field(kw_only=True)
    """(#9) Per alias, around the prefetch only: Django's, the sync runner's, the async
    runner's."""


class SideRun(NamedTuple):
    outcome: Any  # the parents' state after the prefetch, or the error
    statements: Statements
    queries: Counts


def _django_side(name: str) -> SideRun:
    build, lookup = CASES[name]
    instances = build()
    with SyncCounter() as counter, _sync_statements() as log:
        error = _error_of(lambda: prefetch_related_objects(instances, lookup))
    # the state is read outside the counted window (as in `afetch_differential`)
    return SideRun(error or state_of(instances), log, counter.counts)


def _sync_runner_side(name: str) -> SideRun:
    build, lookup = CASES[name]
    instances = build()
    with SyncCounter() as counter, _sync_statements() as log:
        error = _error_of(lambda: run_core_sync(prefetch_core(instances, lookup), ALIAS))
    return SideRun(error or state_of(instances), log, counter.counts)


async def _async_side(name: str) -> SideRun:
    build, lookup = CASES[name]
    instances = await in_sync(build)
    error = None
    with AsyncCounter() as counter, _async_statements() as log:
        try:
            await run_scopeless_core(prefetch_core(instances, lookup))
        except Exception as exc:
            error = ("error", type(exc).__name__, str(exc))
    return SideRun(error or state_of(instances), log, counter.counts)


async def prefetch_trio(name: str) -> PrefetchTrio:
    with isolated_content_type_cache():
        django, django_log, django_queries = await in_sync(lambda: _django_side(name))
    with isolated_content_type_cache():
        sync_runner, sync_log, sync_queries = await in_sync(lambda: _sync_runner_side(name))
    with isolated_content_type_cache():
        async_runner, async_log, async_queries = await _async_side(name)
    return PrefetchTrio(
        django,
        sync_runner,
        async_runner,
        django_log,
        sync_log,
        async_log,
        queries=(django_queries, sync_queries, async_queries),
    )


# -- the requests themselves (their `src` consumers arrive with the afetch() cores) -------------


def _batch_size_core(fields: tuple[Any, ...], count: int) -> Any:
    from asyncopation.engine.runner import BatchSize

    return (yield BatchSize(ALIAS, fields, count))


def _evaluate_core(build: Callable[[], Any]) -> Any:
    from asyncopation.engine.runner import Evaluate

    rows = yield Evaluate(build())
    return [snapshot_row(row) for row in rows]


# name -> the fields a `BatchSize` names (Django's `in_bulk` passes `[opts.pk]`)
BATCH_FIELDS: dict[str, Callable[[], tuple[Any, ...]]] = {
    "book-pk": lambda: (Book._meta.pk,),
    "two-fields": lambda: (Book._meta.pk, Book._meta.get_field("title")),
    "no-field": lambda: (),
}
# name -> the QuerySet an `Evaluate` names
EVALUATIONS: dict[str, Callable[[], Any]] = {
    "instances": lambda: Book.objects.order_by("pk")[:5],
    "values": lambda: Book.objects.order_by("pk").values("pk", "title")[:5],
    "values-list": lambda: Book.objects.order_by("pk").values_list("pk", "price")[:5],
    "values-list-flat": lambda: Book.objects.order_by("pk").values_list("title", flat=True)[:5],
    "empty": lambda: Book.objects.none(),
}


@dataclass(frozen=True)
class RequestTrio:
    django: Any
    sync_runner: Any
    async_runner: Any
    queries: tuple[Counts, Counts, Counts]  # (#9) Django's, the sync runner's, the async runner's


async def _request_trio(
    django: Callable[[], Any], sync_runner: Callable[[], Any], async_runner: Callable[[], Any]
) -> RequestTrio:
    """Each side counted in the thread or task that runs it (`tests.support.capture.counts`)."""
    django_value, django_queries = await in_sync(lambda: counted_sync(django))
    sync_value, sync_queries = await in_sync(lambda: counted_sync(sync_runner))
    async_value, async_queries = await counted_async(async_runner)
    return RequestTrio(
        django_value, sync_value, async_value, (django_queries, sync_queries, async_queries)
    )


async def batch_size_trio(name: str, count: int) -> RequestTrio:
    fields = BATCH_FIELDS[name]

    def django() -> int:
        return connections[ALIAS].ops.bulk_batch_size(list(fields()), list(range(count)))

    return await _request_trio(
        django,
        lambda: run_core_sync(_batch_size_core(fields(), count), ALIAS),
        lambda: run_scopeless_core(_batch_size_core(fields(), count)),
    )


async def evaluate_trio(name: str) -> RequestTrio:
    build = EVALUATIONS[name]
    return await _request_trio(
        lambda: [snapshot_row(row) for row in build()],
        lambda: run_core_sync(_evaluate_core(build), ALIAS),
        lambda: run_scopeless_core(_evaluate_core(build)),
    )

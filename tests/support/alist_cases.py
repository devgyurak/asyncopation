"""Cases and outcomes for the `aq(...).alist()` integration tests (control flow lives here)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from django.db.models import Count, QuerySet

from harness.catalog.models import Author, Book, Order, Tag
from tests.support.aio import wait_until
from tests.support.capture.counts import AsyncCounter, Counts, SyncCounter
from tests.support.differential import (
    DifferentialResult,
    Outcome,
    error_name,
    outcome_of,
    run_differential,
    run_sync,
)
from tests.support.evaluators import ASYNCOPATION, Evaluator
from tests.support.seeded import books_manager_of, in_sync
from tests.support.slow_sql import new_token, sleep_sql, statements_running
from tests.support.unions import union_of

ALIAS = "default"


def failing_statement() -> QuerySet[Book]:
    return Book.objects.extra(where=["bogus_col = 1"])


def unknown_alias() -> QuerySet[Book]:
    return Book.objects.using("nope")


def slow_statement(pk: int, token: str) -> QuerySet[Book]:
    """One book (one pk: MySQL / MariaDB sleep per scanned row) behind a sleep carrying `token`."""
    return Book.objects.filter(pk=pk).extra(where=[sleep_sql(token)])


def _books_ascending() -> QuerySet[Book]:
    return Book.objects.order_by("pk")[:5]


def _books_descending() -> QuerySet[Book]:
    return Book.objects.order_by("-pk")[:5]


def _manager_evaluator() -> Evaluator:
    from asyncopation import aq

    return Evaluator("manager", lambda manager: list(manager.all()), lambda m: aq(m).alist())


def _chain_evaluator(chain: Callable[[Any], Any]) -> Evaluator:
    """Sync `list(chain(manager))` against `await chain(aq(manager)).alist()`."""
    from asyncopation import aq

    return Evaluator("chain", lambda m: list(chain(m)), lambda m: chain(aq(m)).alist())


async def manager_chain_differential(
    manager_of: Callable[[], Any], chain: Callable[[Any], Any]
) -> DifferentialResult:
    """A related manager followed by QuerySet methods (`chain`), sync against `aq(manager)`."""
    return await run_differential(manager_of, _chain_evaluator(chain))


def books_of_manager(tag: Any) -> Any:
    return tag.books


def books_all_of(tag: Any) -> Any:
    return tag.books.all()


def all_then_filter_by_peer(peer: str, source: Any) -> Any:
    return source.all().filter(tags__name=peer).order_by("pk")


def filter_by_peer(peer: str, source: Any) -> Any:
    return source.filter(tags__name=peer).order_by("pk")


async def tag_as_loaded_by_sync(tag: Any) -> Any:
    return tag


async def tag_as_loaded_by_aq(tag: Any) -> Any:
    """The same tag read through `aq()`: its instance carries FETCH_RAISE_PEERS, and so does its
    manager."""
    from asyncopation import aq
    from harness.catalog.models import Tag

    (loaded,) = await aq(Tag.objects.filter(pk=tag.pk)).alist()
    return loaded


async def manager_differential(author: Author) -> DifferentialResult:
    """Sync `list(author.books.all())` against `await aq(author.books).alist()`."""

    def build() -> Any:
        return books_manager_of(author)

    return await run_differential(build, _manager_evaluator())


@dataclass(frozen=True)
class KnownRelatedIdentity:
    rows: int
    shared_with_owner: list[bool]


async def related_manager_identity(author: Author) -> KnownRelatedIdentity:
    """Whether every book of `await aq(author.books).alist()` caches `author` itself."""
    from asyncopation import aq

    books = await aq(books_manager_of(author)).alist()
    return KnownRelatedIdentity(
        len(books), [book._state.fields_cache.get("author") is author for book in books]
    )


async def wait_pool_settled(alias: str = ALIAS) -> None:
    """Wait until no connection of the alias is in use or waited for (replacements finished)."""
    from asyncopation.connection import registry

    async def settled() -> bool:
        stats = registry.pool_stats(alias)
        return stats.in_use == 0 and stats.waiting == 0

    await wait_until(settled)


def pool_in_use(alias: str = ALIAS) -> int:
    from asyncopation.connection import registry

    return registry.pool_stats(alias).in_use


@dataclass(frozen=True)
class GatherOutcome:
    sync: tuple[Outcome, Outcome]
    asynchronous: tuple[Outcome, Outcome]
    in_use_after: int


async def gathered_alists() -> GatherOutcome:
    """Two different `alist()` calls at once on one alias, with the sync results as reference."""
    from asyncopation import aq

    builds = (_books_ascending, _books_descending)
    sync = (
        await run_sync(builds[0], ASYNCOPATION["list"]),
        await run_sync(builds[1], ASYNCOPATION["list"]),
    )
    first, second = await asyncio.gather(  # each outcome counted inside its own gather child
        outcome_of(lambda: aq(builds[0]()).alist()),
        outcome_of(lambda: aq(builds[1]()).alist()),
    )
    await wait_pool_settled()
    return GatherOutcome(sync, (first, second), pool_in_use())


@dataclass(frozen=True)
class CancelOutcome:
    cancelled: bool  # the statement was running on the server and the task ended cancelled
    in_flight_right_after: int  # when the cancelled task is done, before any wait
    in_use_right_after: int
    next_rows: int
    in_use_after: int


async def cancelled_alist_then_next() -> CancelOutcome:
    """Cancel an `alist()` once its statement runs on the server (not merely in the executor: the
    pool acquire comes first), then run another `alist()` on the alias."""
    from asyncopation import aq
    from asyncopation.connection import registry

    pk = await in_sync(lambda: Book.objects.order_by("pk").values_list("pk", flat=True)[0])
    token = new_token()
    task = asyncio.ensure_future(aq(slow_statement(pk, token)).alist())

    seen = False

    async def on_the_server() -> bool:
        nonlocal seen
        seen = await statements_running(token) >= 1
        return seen or task.done()  # done: it failed (or ended) before it was seen

    try:
        await wait_until(on_the_server, within=10.0)
    except BaseException:
        task.cancel()  # never leave the statement and its connection behind a failed wait
        await asyncio.wait([task])
        raise
    reached_server = seen and not task.done()  # seen on the server and still running
    task.cancel()
    (outcome,) = await asyncio.gather(task, return_exceptions=True)
    in_flight_right_after, in_use_right_after = registry.in_flight(ALIAS), pool_in_use()
    await wait_pool_settled()
    rows = await aq(_books_ascending()).alist()
    await wait_pool_settled()
    cancelled = reached_server and isinstance(outcome, asyncio.CancelledError)
    return CancelOutcome(
        cancelled, in_flight_right_after, in_use_right_after, len(rows), pool_in_use()
    )


@dataclass(frozen=True)
class SharedWrapperOutcome:
    results: tuple[list[Any], list[Any]]
    cached: list[Any]

    @property
    def result_is_the_cache_list(self) -> tuple[bool, bool]:
        return (self.results[0] is self.cached, self.results[1] is self.cached)


async def concurrent_alists_on_one_wrapper() -> SharedWrapperOutcome:
    """Two concurrent `alist()` calls on the SAME wrapper, and the cache they leave behind."""
    from asyncopation import aq

    wrapper = aq(_books_ascending())
    first, second = await asyncio.gather(wrapper.alist(), wrapper.alist())
    return SharedWrapperOutcome((first, second), wrapper.queryset._result_cache)


def _union_values() -> QuerySet[Book, dict[str, Any]]:
    union = union_of(Book.objects.filter(pk__lt=5), Book.objects.filter(pk__gt=40))
    return union.values("title").order_by("pages", "pk")


@dataclass(frozen=True)
class GatheredUnionOutcome:
    sync: Outcome
    asynchronous: tuple[Outcome, Outcome]
    selected_before: dict[str, Any]
    selected_after: dict[str, Any]


async def gathered_union_values_on_one_wrapper() -> GatheredUnionOutcome:
    """Two overlapping `alist()` calls on ONE union+values wrapper (compiling it adds
    `__orderbycol<N>` entries to the `selected` dict of a Query they share), and whether it changed."""
    from asyncopation import aq

    sync = await run_sync(_union_values, ASYNCOPATION["list"])
    wrapper = aq(_union_values())
    before = dict(wrapper.queryset.query.selected or {})
    first, second = await asyncio.gather(  # each one counted inside its own gather child
        outcome_of(wrapper.alist), outcome_of(wrapper.alist)
    )
    return GatheredUnionOutcome(
        sync,
        (first, second),
        before,
        dict(wrapper.queryset.query.selected or {}),
    )


@dataclass(frozen=True)
class CacheOutcome:
    original_cache: Any
    wrapper_cache: Any
    rows: list[Any]


async def alist_cache_placement() -> CacheOutcome:
    """Where `aq(qs).alist()` leaves its result cache: on the wrapper's clone, not on `qs`."""

    return await _cache_outcome(Book.objects.order_by("pk")[:3])


async def alist_cache_placement_of_fetch_raise() -> CacheOutcome:
    """The same for a QuerySet the user already switched to FETCH_RAISE: still a clone gets filled."""
    from django.db.models import FETCH_RAISE  # ty: ignore[missing-module-member] - missing from django-types

    return await _cache_outcome(Book.objects.order_by("pk")[:3].fetch_mode(FETCH_RAISE))  # ty: ignore[missing-attribute] - missing from django-types


async def _cache_outcome(original: QuerySet[Book]) -> CacheOutcome:
    from asyncopation import aq

    wrapper = aq(original)
    rows = await wrapper.alist()
    return CacheOutcome(original._result_cache, wrapper.queryset._result_cache, rows)


@dataclass(frozen=True)
class PrefetchOutcome:
    queries: Counts  # (#9) per alias, asyncopation's
    sync_queries: Counts  # Django's
    async_pks: list[Any]
    sync_pks: list[Any]


def _author_with_prefetched_books() -> Any:
    queryset = Author.objects.prefetch_related("books").filter(books__isnull=False)
    return queryset.order_by("pk").first()


async def alist_of_a_prefetched_manager() -> PrefetchOutcome:
    """`aq(author.books)` after `prefetch_related("books")`: the cached rows, no statement."""
    from asyncopation import aq

    author = await in_sync(_author_with_prefetched_books)
    expected: list[Any] = []
    sync_queries = await in_sync(lambda: _counts_of(lambda: expected.extend(author.books.all())))
    with AsyncCounter() as counter:
        rows = await aq(author.books).alist()
    return PrefetchOutcome(
        counter.counts, sync_queries, [r.pk for r in rows], [r.pk for r in expected]
    )


@dataclass(frozen=True)
class PrefetchedAllOutcome:
    queries: Counts  # (#9) per alias, asyncopation's
    sync_queries: Counts  # Django's
    same_objects: list[bool]
    expected_count: int


async def alist_of_all_of_a_prefetched_manager() -> PrefetchedAllOutcome:
    """`aq(author.books).all().alist()` after `prefetch_related("books")`: as `author.books.all()`
    (the cached queryset, unchained), the very same instances and no statement."""
    from asyncopation import aq

    author = await in_sync(_author_with_prefetched_books)
    expected: list[Any] = []
    sync_queries = await in_sync(lambda: _counts_of(lambda: expected.extend(author.books.all())))
    with AsyncCounter() as counter:
        rows = await aq(author.books).all().alist()
    return PrefetchedAllOutcome(
        counter.counts,
        sync_queries,
        [row is cached for row, cached in zip(rows, expected, strict=True)],
        len(expected),
    )


@dataclass(frozen=True)
class PrefetchedAllAllOutcome:
    statements: Counts  # (#9) per alias, asyncopation's
    sync_statements: Counts  # Django's


async def alist_of_all_of_all_of_a_prefetched_manager() -> PrefetchedAllAllOutcome:
    """`aq(author.books).all().all().alist()` after `prefetch_related("books")`: as Django's
    `author.books.all().all()`, a new unevaluated QuerySet, so one statement."""
    from asyncopation import aq

    author = await in_sync(_author_with_prefetched_books)
    sync_counts = await in_sync(lambda: _counts_of(lambda: list(author.books.all().all())))
    with AsyncCounter() as counter:
        await aq(author.books).all().all().alist()
    return PrefetchedAllAllOutcome(counter.counts, sync_counts)


@dataclass(frozen=True)
class PrefetchedReadOutcome:
    statements: Counts  # (#9) per alias, asyncopation's
    sync_statements: Counts  # Django's
    async_result: Any
    sync_result: Any


# subject -> (owner model, relation): a many-to-many manager either way and a generic relation on
# both models that have one (issue #18); the owner is the first that has rows behind the relation.
_PREFETCHED_RELATIONS = {
    "tags": (Book, "tags"),
    "tag-books": (Tag, "books"),
    "author-comments": (Author, "comments"),
    "book-comments": (Book, "comments"),
}


def prefetched_manager(subject: str) -> Any:
    """The prefetched related manager of `subject`: `books` (an author with at least two books, so
    the order across rows is checked), `orders` (a book with two orders; Order has no default
    ordering), `empty` (a book without orders) or one of `_PREFETCHED_RELATIONS`."""
    if subject in _PREFETCHED_RELATIONS:
        model, name = _PREFETCHED_RELATIONS[subject]
        owner: Any = (
            model.objects.prefetch_related(name)
            .annotate(n=Count(name))
            .filter(n__gte=1)
            .order_by("pk")
            .first()
        )
        assert owner is not None, f"the seed has no {model.__name__} with {name}"
        return getattr(owner, name)
    if subject == "books":
        author: Any = (
            Author.objects.prefetch_related("books")
            .annotate(n_books=Count("books"))
            .filter(n_books__gte=2)
            .order_by("pk")
            .first()
        )
        assert author is not None
        return author.books
    book: Any = Book.objects.prefetch_related("orders").order_by("pk").first()
    assert book is not None
    expected = {"orders": 2, "empty": 0}[subject]
    cached = len(book.orders.all())
    assert cached == expected, f"the {subject} subject has {cached} cached rows, not {expected}"
    return book.orders


def _add_two_orders() -> None:
    book = Book.objects.order_by("pk").first()
    Order.objects.bulk_create([Order(book=book, quantity=1), Order(book=book, quantity=2)])


def _read_runs(manager: Any, wrapper: Any, pk: int) -> dict[str, tuple[Any, Any]]:
    """name -> (Django's call, the Asyncopation coroutine function) over one manager."""
    return {
        "acount": (lambda: manager.count(), lambda: wrapper.acount()),
        "aexists": (lambda: manager.exists(), lambda: wrapper.aexists()),
        "aget": (lambda: manager.get(pk=pk).pk, lambda: _pk_of(wrapper.aget(pk=pk))),
        "aget-missing": (lambda: manager.get(pk=0), lambda: wrapper.aget(pk=0)),
        "afirst": (lambda: _pk_or_none(manager.first()), lambda: _first_pk(wrapper)),
        "async for": (lambda: [row.pk for row in manager.all()], lambda: _pks_of(wrapper)),
    }


def _sync_prefetched_read(subject: str, name: str) -> tuple[Counts, Any]:
    manager = prefetched_manager(subject)
    cached = list(manager.all())
    sync_call = _read_runs(manager, None, cached[0].pk if cached else 0)[name][0]
    result: list[Any] = []

    def run() -> None:
        try:
            result.append(("ok", sync_call()))
        except Exception as error:
            result.append(("error", error_name(error), str(error)))

    return _counts_of(run), result[0]


async def read_of_a_prefetched_manager(subject: str, name: str) -> PrefetchedReadOutcome:
    """`aq(<prefetched manager>).<read>` against the same read on Django's related manager: the
    number of statements and the result (or the exception's qualified type name and message)."""
    from asyncopation import aq

    if subject == "orders":
        await in_sync(_add_two_orders)
    sync_statements, sync_result = await in_sync(lambda: _sync_prefetched_read(subject, name))
    manager = await in_sync(lambda: prefetched_manager(subject))
    cached = await in_sync(lambda: list(manager.all()))
    wrapper = aq(manager)
    run = _read_runs(manager, wrapper, cached[0].pk if cached else 0)[name][1]
    with AsyncCounter() as counter:
        try:
            result = ("ok", await run())
        except Exception as error:
            result = ("error", error_name(error), str(error))
    return PrefetchedReadOutcome(counter.counts, sync_statements, result, sync_result)


def _filled_orders() -> Any:
    """A QuerySet of `Order` whose cache was filled by a synchronous evaluation (FETCH_ONE)."""
    _add_two_orders()
    evaluated = Order.objects.all()
    list(evaluated)
    return evaluated


def _prefetched_tag_books() -> Any:
    """The prefetched `books` manager of a tag that has books (Book.author is not a known related
    object of a many-to-many manager, so reading it needs a fetch)."""
    tag: Any = (
        Tag.objects.prefetch_related("books").filter(books__isnull=False).order_by("pk").first()
    )
    assert tag is not None
    return tag.books


def _fetch_mode_subject(subject: str) -> tuple[Any, str, int]:
    """(what `aq()` wraps, the relation to read on the result, a pk to `aget`)."""
    if subject == "prefetched-books":
        manager = _prefetched_tag_books()
        return manager, "author", manager.all()[0].pk
    filled = _filled_orders()
    pk = filled[0].pk
    return filled, "book", pk


async def _instance_read_over_a_shared_cache(subject: str, read: str) -> tuple[Any, str]:
    """The first instance a read (`aget`, `afirst`, `alist`, `async for`) returns over a wrapper that
    shares a filled cache in a user fetch mode (`prefetched-books`, `evaluated-orders`,
    `empty-or-evaluated-orders`), and the name of a relation of it that needs a fetch."""
    from asyncopation import aq

    source, relation, pk = await in_sync(lambda: _fetch_mode_subject(subject))
    wrapper = aq(source)
    if subject == "empty-or-evaluated-orders":
        wrapper = aq(Order.objects.none()) | source
    instance = await {
        "aget": lambda: wrapper.aget(pk=pk),
        "afirst": lambda: wrapper.afirst(),
        "alist": lambda: _first_of(wrapper.alist()),
        "async for": lambda: _first_of_iteration(wrapper),
    }[read]()
    return instance, relation


async def relation_access_after_a_read_over_a_shared_cache(subject: str, read: str) -> str:
    """`ok` or the exception name of reading a relation of the instance the read returned: the
    engine's own clones are FETCH_RAISE_PEERS, whatever mode the shared cache was filled in."""
    instance, relation = await _instance_read_over_a_shared_cache(subject, read)
    try:
        getattr(instance, relation)
    except Exception as error:
        return type(error).__name__
    return "ok"


async def instance_mode_after_a_read_over_a_shared_cache(subject: str, read: str) -> Any:
    """The fetch mode of the instance the read returned, without touching a relation."""
    instance, _ = await _instance_read_over_a_shared_cache(subject, read)
    return instance._state.fetch_mode


async def _first_of(awaitable: Any) -> Any:
    return (await awaitable)[0]


async def _first_of_iteration(wrapper: Any) -> Any:
    async for row in wrapper:
        return row
    raise AssertionError("the wrapper yielded no row")


def _pk_or_none(row: Any) -> int | None:
    return None if row is None else row.pk


async def _pk_of(awaitable: Any) -> int:
    return (await awaitable).pk


async def _first_pk(wrapper: Any) -> int | None:
    return _pk_or_none(await wrapper.afirst())


async def _pks_of(wrapper: Any) -> list[int]:
    return [row.pk async for row in wrapper]


def _counts_of(run: Callable[[], Any]) -> Counts:
    """The query counts per alias of ``run()`` on the sync ORM (#9)."""
    with SyncCounter() as counter:
        run()
    return counter.counts


# (an empty QuerySet, a QuerySet whose cache is filled) -> the combination, and the statements Django
# runs for it (measured against Django 6.1: each hands back the evaluated operand, 0 statements).
FILLED_OPERAND_SHAPES = [
    pytest.param(lambda empty, filled: empty | filled, 0, id="empty-or-filled"),
    pytest.param(lambda empty, filled: filled | empty, 0, id="filled-or-empty"),
    pytest.param(lambda empty, filled: empty ^ filled, 0, id="empty-xor-filled"),
    pytest.param(lambda empty, filled: empty.union(filled), 0, id="empty-union-filled"),
]


@dataclass(frozen=True)
class FilledOperandOutcome:
    sync_statements: Counts  # (#9) per alias, Django's
    statements: Counts  # asyncopation's
    same_pks: bool
    row_count: int


def _filled_operand_books() -> QuerySet[Book]:
    return Book.objects.filter(pages__gt=300).order_by("-pk")


def _sync_filled_operand(shape: Callable[[Any, Any], Any]) -> tuple[Counts, list[int]]:
    filled = _filled_operand_books()
    list(filled)
    with SyncCounter() as counter:
        rows = list(shape(Book.objects.none(), filled))
    return counter.counts, [row.pk for row in rows]


async def alist_of_a_combination_with_a_filled_operand(
    shape: Callable[[Any, Any], Any],
) -> FilledOperandOutcome:
    """`shape(none(), u)` after `u` was evaluated: statements run and rows, sync against async."""
    from asyncopation import aq

    sync_statements, sync_pks = await in_sync(lambda: _sync_filled_operand(shape))
    filled = aq(_filled_operand_books())
    await filled.alist()
    with AsyncCounter() as counter:
        rows = await shape(aq(Book.objects.none()), filled).alist()
    return FilledOperandOutcome(
        sync_statements, counter.counts, [row.pk for row in rows] == sync_pks, len(rows)
    )


@dataclass(frozen=True)
class FilledOperandReadOutcome:
    sync_statements: Counts  # (#9) per alias, Django's
    statements: Counts  # asyncopation's
    sync_result: Any
    async_result: Any


_SYNC_OPERATIONS: dict[str, Callable[[Any], Any]] = {
    "alist": lambda queryset: [row.pk for row in queryset],
    "acount": lambda queryset: queryset.count(),
    "aexists": lambda queryset: queryset.exists(),
    "afirst": lambda queryset: _pk_or_none(queryset.first()),
}


async def _alist_pks(wrapper: Any) -> list[int]:
    return [row.pk for row in await wrapper.alist()]


_ASYNC_OPERATIONS: dict[str, Callable[[Any], Any]] = {
    "alist": _alist_pks,
    "acount": lambda wrapper: wrapper.acount(),
    "aexists": lambda wrapper: wrapper.aexists(),
    "afirst": _first_pk,
}

FILLED_OPERAND_READS = [
    pytest.param(shape.values[0], operation, id=f"{shape.id}-{operation}")
    for shape in FILLED_OPERAND_SHAPES
    for operation in _SYNC_OPERATIONS
]


def _sync_filled_operand_read(
    shape: Callable[[Any, Any], Any], operation: str
) -> tuple[Counts, Any, Any]:
    filled = _filled_operand_books()
    list(filled)
    combined = shape(Book.objects.none(), filled)
    statements = _counts_of(lambda: _SYNC_OPERATIONS[operation](combined))
    return statements, _SYNC_OPERATIONS[operation](combined), filled


async def read_of_a_combination_with_a_filled_operand(
    shape: Callable[[Any, Any], Any], operation: str
) -> FilledOperandReadOutcome:
    """`operation` over `shape(none(), u)` with `u` evaluated synchronously: Django hands back `u`
    and reads its cache; the wrapper, which shares that cache, runs no statement either."""
    from asyncopation import aq

    sync_statements, sync_result, filled = await in_sync(
        lambda: _sync_filled_operand_read(shape, operation)
    )
    combined = shape(aq(Book.objects.none()), aq(filled))
    with AsyncCounter() as counter:
        async_result = await _ASYNC_OPERATIONS[operation](combined)
    return FilledOperandReadOutcome(sync_statements, counter.counts, sync_result, async_result)


def _filled_identity_manager() -> Any:
    from django.db.models import Manager

    from tests.support.aq_wrapper import IdentityQuerySet

    class _Manager(Manager):
        def get_queryset(self) -> Any:
            return stored

    stored = IdentityQuerySet(model=Book).order_by("pk")
    list(stored)
    return _Manager()


def _sync_same_all() -> tuple[Counts, list[int]]:
    manager = _filled_identity_manager()
    with SyncCounter() as counter:
        rows = list(manager.get_queryset().same().all())
    return counter.counts, [row.pk for row in rows]


async def alist_of_all_of_a_user_method_result_over_a_prefetched_manager() -> FilledOperandOutcome:
    """`aq(manager).same().all().alist()` where the manager's QuerySet has a filled cache and `same()`
    returns its receiver: `all()` of that cached QuerySet is a new query, in Django and here."""
    from asyncopation import aq

    sync_statements, sync_pks = await in_sync(_sync_same_all)
    manager = await in_sync(_filled_identity_manager)
    with AsyncCounter() as counter:
        rows = await aq(manager).same().all().alist()
    return FilledOperandOutcome(
        sync_statements, counter.counts, [row.pk for row in rows] == sync_pks, len(rows)
    )


@dataclass(frozen=True)
class AllAfterAlistOutcome:
    queries: Counts  # (#9) per alias, asyncopation's second `alist()`
    sync_queries: Counts  # Django's second `list(manager.all())`
    rows: int
    expected: int


async def alist_of_all_after_alist() -> AllAfterAlistOutcome:
    """`w = aq(Author.objects); await w.alist(); await w.all().alist()`: sync `Author.objects.all()` is a new,
    unevaluated QuerySet each call, so the second `alist()` must run a statement of its own."""
    from asyncopation import aq

    wrapper = aq(Author.objects)
    await wrapper.alist()
    with AsyncCounter() as counter:
        rows = await wrapper.all().alist()
    sync_queries, expected = await in_sync(_sync_all_after_list)
    return AllAfterAlistOutcome(counter.counts, sync_queries, len(rows), expected)


def _sync_all_after_list() -> tuple[Counts, int]:
    """Django's `manager = Author.objects; list(manager.all()); list(manager.all())`: the counts
    of the second read and its number of rows."""
    manager = Author.objects
    list(manager.all())
    rows: list[Any] = []
    return _counts_of(lambda: rows.extend(manager.all())), len(rows)

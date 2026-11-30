"""`run_scopeless_core` and the single-level prefetch core over recording drivers (no database).

Cores here record what they see at each synchronous stretch: whether a Django connection entry
exists (`compile_scope` is open) and the exceptions that reach them.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from django.apps.registry import Apps
from django.db import models
from django.db.models import FETCH_ONE  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation.engine.compiled import ResultKind
from asyncopation.engine.prefetch_level import prefetch_level_core
from asyncopation.engine.runner import (
    BatchSize,
    Compile,
    Convert,
    Core,
    Evaluate,
    Execute,
    run_core,
    run_scopeless_core,
)
from harness.catalog.models import Author, AuthorProfile, Book
from tests.support import connection_entry
from tests.support.engine.evaluate import ALIAS, CompileEnv

OTHER = "other"
AUTHOR_ROWS = [
    (10, "ann", "ann@example.com", date(1980, 5, 6), 5),
    (11, "bob", "bob@example.com", None, None),
]


def _in_scope() -> bool:
    return connection_entry.has_entry(ALIAS) or connection_entry.has_entry(OTHER)


def request_types(requests: list[Any]) -> list[type]:
    return [type(request) for request in requests]


def attribute_of(objects: list[Any], name: str) -> list[Any]:
    """``name`` of each of ``objects`` (``pk``, ``title``, ...)."""
    return [getattr(obj, name) for obj in objects]


# -- cores ------------------------------------------------------------------------------------


def evaluating_core(queryset: Any, log: list[Any]) -> Core[list[Any]]:
    """Evaluates ``queryset``; logs the scope state of each stretch and of its `finally`."""
    try:
        log.append(("before", _in_scope()))
        rows = yield Evaluate(queryset)
        log.append(("after", _in_scope()))
        return rows
    finally:
        log.append(("finally", _in_scope()))


def catching_evaluate_core(queryset: Any) -> Core[str]:
    """Handles the error of its `Evaluate` request itself."""
    try:
        yield Evaluate(queryset)
    except Exception as exc:
        return f"caught {type(exc).__name__}"
    return "no error"


def batch_size_core(alias: str, fields: tuple[Any, ...], count: int) -> Core[int]:
    return (yield BatchSize(alias, fields, count))


def mixing_core(request: Any, log: list[str]) -> Core[Any]:
    """Yields ``request`` and records every exception that reaches it."""
    try:
        return (yield request)
    except BaseException as exc:
        log.append(type(exc).__name__)
        raise


def raising_finally_core(queryset: Any, error: BaseException) -> Core[Any]:
    """A core whose cleanup raises ``error`` when the run is closed."""
    try:
        return (yield Evaluate(queryset))
    finally:
        raise error


# The three compile-scope requests (`run_scopeless_core` refuses them) and the two scopeless ones
# (`run_core` refuses them).
def scoped_requests() -> dict[str, Any]:
    query = Book.objects.all().query
    return {
        "compile": Compile(query, ResultKind.MULTI),
        "execute": Execute(None),  # ty: ignore[invalid-argument-type] - never served
        "convert": Convert(None, None, None, []),  # ty: ignore[invalid-argument-type]
    }


def scopeless_requests() -> dict[str, Any]:
    return {
        "evaluate": Evaluate(Book.objects.all()),
        "batch-size": BatchSize(ALIAS, (Book._meta.pk,), 3),
    }


# -- runs -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    """How a run ended: its result or error, and what the core logged."""

    result: Any = None
    error: BaseException | None = None
    log: list[Any] = field(default_factory=list)
    cancelled: bool = False

    @property
    def error_type(self) -> str | None:
        return None if self.error is None else type(self.error).__name__

    @property
    def notes(self) -> tuple[str, ...]:
        return tuple(getattr(self.error, "__notes__", ()))


async def scopeless(core: Core[Any], log: list[Any] | None = None) -> Outcome:
    """Run ``core`` with ``run_scopeless_core``."""
    log = [] if log is None else log
    try:
        result = await run_scopeless_core(core)
    except BaseException as exc:
        return Outcome(error=exc, log=log)
    return Outcome(result=result, log=log)


async def scoped(core: Core[Any], log: list[Any]) -> Outcome:
    """Run ``core`` with ``run_core`` on the default alias."""
    try:
        result = await run_core(core, ALIAS)
    except BaseException as exc:
        return Outcome(error=exc, log=log)
    return Outcome(result=result, log=log)


async def cancelled_in_flight(env: CompileEnv, core: Core[Any], log: list[Any]) -> Outcome:
    """Hold the core's statement, cancel the run, report how it ended."""
    hold = env.default.hold_statements()
    task = asyncio.ensure_future(run_scopeless_core(core))
    await hold.wait_entered()
    task.cancel()
    await asyncio.wait([task])
    if task.cancelled():
        return Outcome(error=_cancellation(task), log=log, cancelled=True)
    return Outcome(error=task.exception(), log=log)


def _cancellation(task: asyncio.Future[Any]) -> BaseException | None:
    try:
        task.result()
    except asyncio.CancelledError as cancelled:
        return cancelled
    return None


def django_batch_size(fields: tuple[Any, ...], count: int) -> int:
    """What Django's own (never connected) PostgreSQL wrapper answers for ``count`` objects, given
    as the list ``in_bulk`` passes: no I/O."""
    from tests.support.compile_wrappers import make_real_pg_wrapper

    return make_real_pg_wrapper(ALIAS).ops.bulk_batch_size(list(fields), list(range(count)))


# -- the prefetch core ------------------------------------------------------------------------


def saved_book(pk: int, author_id: int | None, alias: str = ALIAS, mode: Any = FETCH_ONE) -> Book:
    """A ``Book`` as if loaded from ``alias`` in ``mode`` (no relation cached)."""
    book = Book(pk=pk, title=f"book-{pk}", author_id=author_id)
    book._state.adding = False
    book._state.db = alias
    book._state.fetch_mode = mode  # ty: ignore[missing-attribute] - missing from django-types
    return book


def three_books(alias: str = ALIAS) -> list[Book]:
    """Books 1 and 3 by author 10, book 2 by author 11."""
    return [saved_book(1, 10, alias), saved_book(2, 11, alias), saved_book(3, 10, alias)]


@dataclass(frozen=True)
class PrefetchState:
    """The relation caches of the books after a prefetch run."""

    author_pks: tuple[int | None, ...]  # `None`: not cached, or cached as `None`
    cached: tuple[bool, ...]  # the relation cache has an entry
    prepared: tuple[bool, ...]  # `_prefetched_objects_cache == {}` set on each book
    shared_authors: bool  # books 1 and 3 hold the same Author object


def prefetch_state(books: list[Book]) -> PrefetchState:
    cached = [
        book._state.fields_cache.get("author", "<missing>")  # ty: ignore[missing-attribute]
        for book in books
    ]  # the relation cache, read without the descriptor (it would raise or fetch)
    pks = tuple(getattr(author, "pk", None) for author in cached)  # missing or cached as None
    prepared = tuple(getattr(book, "_prefetched_objects_cache", None) == {} for book in books)
    shared = len(cached) == 3 and isinstance(cached[0], Author) and cached[0] is cached[2]
    present = tuple(author != "<missing>" for author in cached)
    return PrefetchState(pks, present, prepared, shared)


async def prefetch_authors(env: CompileEnv, books: list[Book]) -> Outcome:
    env.default.queue(list(AUTHOR_ROWS))
    return await scopeless(prefetch_level_core(books, "author"))


def cache_authors(books: list[Book], authors: list[Author | None]) -> None:
    """Cache ``authors`` as the books' relation, as an assignment or `select_related` would."""
    for book, author in zip(books, authors, strict=True):
        Book.author.field.set_cached_value(book, author)  # ty: ignore[missing-attribute]


async def prefetch_authors_queued(env: CompileEnv, books: list[Book]) -> list[Any]:
    """Prefetch the authors of ``books``; the rows are the ones the test queued."""
    return await run_scopeless_core(prefetch_level_core(books, "author"))


def prefetched_keys(queryset: Any) -> list[Any]:
    """The key tuples the prefetch QuerySet filters on (the right side of its ``TupleIn``)."""
    (condition,) = queryset.query.where.children
    return list(condition.rhs)


async def prefetch_cancelled_before_the_evaluation_ends(
    env: CompileEnv, books: list[Book]
) -> Outcome:
    log: list[Any] = []
    core = prefetch_level_core(books, "author")  # referenced: garbage collection must not close it
    return await cancelled_in_flight(env, core, log)


async def prefetch_while_another_task_assigns(env: CompileEnv, books: list[Book]) -> Author:
    """Run the prefetch; while its statement is in flight another task sets ``books[0].author``.
    Returns the author that task assigned."""
    assigned = Author(pk=99, name="assigned")

    async def assign() -> None:
        books[0].author = assigned

    env.default.during = assign
    env.default.queue(list(AUTHOR_ROWS))
    await run_scopeless_core(prefetch_level_core(books, "author"))
    return assigned


async def prefetch_on_another_alias(env: CompileEnv) -> tuple[int, int]:
    """Prefetch the authors of books loaded from ``other``: (statements on default, on other)."""
    env.other.queue(list(AUTHOR_ROWS))
    await run_scopeless_core(prefetch_level_core(three_books(OTHER), "author"))
    return len(env.default.statements), len(env.other.statements)


def requests_of(core: Core[Any], answers: list[Any]) -> list[Any]:
    """Drive ``core`` by hand, answering each request with the next of ``answers``; the requests."""
    requests: list[Any] = []
    try:
        request = next(core)
        while True:
            requests.append(request)
            request = core.send(answers[len(requests) - 1])
    except StopIteration:
        return requests


# -- refusals ---------------------------------------------------------------------------------

_registry = Apps()


def _meta(**options: Any) -> type:
    return type("Meta", (), {"app_label": "prefetch_level_unit", "apps": _registry, **options})


class PrefetchingManager(models.Manager):
    """A base manager whose QuerySet has its own `prefetch_related` lookup (#17's case)."""

    def get_queryset(self) -> Any:
        return super().get_queryset().prefetch_related("shelves")


class Owner(models.Model):
    objects = PrefetchingManager()

    Meta = _meta(base_manager_name="objects")

    def __str__(self) -> str:
        return f"owner {self.pk}"


class Shelf(models.Model):
    owner = models.ForeignKey(Owner, on_delete=models.CASCADE, related_name="shelves")

    Meta = _meta()

    def __str__(self) -> str:
        return f"shelf {self.pk}"


def _saved(instance: Any) -> Any:
    instance._state.adding = False
    instance._state.db = ALIAS
    return instance


# (instances, lookup) -> the error `prepare_level` raises before any I/O
REFUSALS: dict[str, tuple[Callable[[], list[Any]], str]] = {
    "forward-one-to-one": (lambda: [_saved(AuthorProfile(pk=1, author_id=10))], "author"),
    "reverse-one-to-one": (lambda: [_saved(Author(pk=10))], "profile"),
    "many-valued": (lambda: [_saved(Author(pk=10))], "books"),
    "nested-lookup": (lambda: three_books(), "author__publisher"),
    "base-manager-with-prefetch-lookups": (lambda: [_saved(Shelf(pk=1, owner_id=2))], "owner"),
    "unknown-name": (lambda: three_books(), "nothing"),
    "not-a-relation": (lambda: three_books(), "title"),
}


async def refusal(env: CompileEnv, case: str) -> tuple[str | None, int]:
    """(the error type, statements run) of prefetching the ``case`` of ``REFUSALS``."""
    build, name = REFUSALS[case]
    outcome = await scopeless(prefetch_level_core(build(), name))
    return outcome.error_type, len(env.default.statements) + len(env.other.statements)

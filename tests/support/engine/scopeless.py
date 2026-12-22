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

from asyncopation.connection import registry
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
from harness.catalog.models import Author, AuthorProfile, Book, Comment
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


def continuing_core(first: Any, second: Any) -> Core[str]:
    """Handles the error of its first `Evaluate` and asks for another one."""
    try:
        yield Evaluate(first)
    except Exception:
        yield Evaluate(second)
        return "continued"
    return "no error"


def stubborn_core(queryset: Any, log: list[str]) -> Core[Any]:
    """Ignores `GeneratorExit` and yields again, so `close()` raises `RuntimeError`."""
    try:
        return (yield Evaluate(queryset))
    except GeneratorExit:
        log.append("ignored GeneratorExit")
        yield Evaluate(queryset)
    return None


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
    in_flight: int = 0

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
    in_flight = registry.in_flight(ALIAS)
    if task.cancelled():
        return Outcome(error=_cancellation(task), log=log, cancelled=True, in_flight=in_flight)
    return Outcome(error=task.exception(), log=log, in_flight=in_flight)


def _cancellation(task: asyncio.Future[Any]) -> BaseException | None:
    try:
        task.result()
    except asyncio.CancelledError as cancelled:
        return cancelled
    return None


async def failed_with_failing_cleanup(env: CompileEnv, error: Exception) -> Outcome:
    """A run whose statement fails with an `Interrupt` (a `BaseException`: not thrown into the core)
    and whose core's `finally` raises ``error`` on close."""
    from tests.support.engine.runs import Interrupt

    env.default.queue(Interrupt("driver interrupted"))
    return await scopeless(raising_finally_core(Book.objects.all(), error))


def django_batch_size(
    fields: tuple[Any, ...], count: int, *, server_side_binding: bool = False
) -> int:
    """What Django's own (never connected) PostgreSQL wrapper answers for ``count`` objects, given
    as the list ``in_bulk`` passes: no I/O. With server-side binding PostgreSQL has a parameter
    limit (``max_query_params`` 65535), so the answer depends on the fields."""
    from asyncopation._django.postgresql import BaseWrapper
    from tests.support.compile_wrappers import PG_SETTINGS

    options = {"server_side_binding": True} if server_side_binding else {}
    settings: Any = {**PG_SETTINGS, "OPTIONS": options}
    wrapper = BaseWrapper(settings, ALIAS)
    return wrapper.ops.bulk_batch_size(list(fields), list(range(count)))


async def batch_size_with_server_side_binding(fields: tuple[Any, ...], count: int) -> Outcome:
    """``BatchSize`` on ``default`` while its compile-only wrapper reports the parameter limit of
    server-side binding (restored afterwards: the wrapper is shared per alias)."""
    from asyncopation.connection import lifecycle

    await lifecycle.ensure_driver(ALIAS)
    features = lifecycle.compile_wrapper(ALIAS).features
    features.__dict__["max_query_params"] = 2**16 - 1
    try:
        return await scopeless(batch_size_core(ALIAS, fields, count))
    finally:
        del features.__dict__["max_query_params"]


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


async def prefetch_authors_queued(books: list[Any]) -> list[Any]:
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


async def prefetch_while_another_task_assigns(
    env: CompileEnv, books: list[Book], pk: int = 10
) -> Author:
    """Run the prefetch; while its statement is in flight another task sets ``books[0].author`` to
    an author with ``pk`` (10, the key the prefetch asked for: only the cache re-check can keep it;
    another pk also changes the key). Returns the author that task assigned."""
    assigned = Author(pk=pk, name="assigned")

    async def assign() -> None:
        books[0].author = assigned

    env.default.during = assign
    env.default.queue(list(AUTHOR_ROWS))
    await run_scopeless_core(prefetch_level_core(books, "author"))
    return assigned


async def prefetch_while_another_task_rekeys(env: CompileEnv, books: list[Book]) -> None:
    """Run the prefetch; while its statement is in flight another task sets
    ``books[0].author_id = 12`` (no relation cached)."""

    async def rekey() -> None:
        books[0].author_id = 12

    env.default.during = rekey
    env.default.queue(list(AUTHOR_ROWS))
    await run_scopeless_core(prefetch_level_core(books, "author"))


async def prefetch_failing(env: CompileEnv, books: list[Book]) -> Outcome:
    """The prefetch, with its statement failing."""
    env.default.queue(RuntimeError("statement failed"))
    return await scopeless(prefetch_level_core(books, "author"))


@dataclass(frozen=True)
class GatheredPrefetches:
    all_cached: bool
    from_first_finished: bool  # every cached author is an object the run that ended first loaded
    results_differ: (
        bool  # the two runs loaded distinct objects (so the check above means something)
    )


async def two_gathered_prefetches(env: CompileEnv, books: list[Book]) -> GatheredPrefetches:
    """Two prefetches of the same books, both in flight before either ends."""
    hold = env.default.hold_statements()
    env.default.queue(list(AUTHOR_ROWS))
    env.default.queue(list(AUTHOR_ROWS))
    finished: list[int] = []
    tasks = [
        asyncio.ensure_future(run_scopeless_core(prefetch_level_core(books, "author")))
        for _ in range(2)
    ]
    for index, task in enumerate(tasks):
        task.add_done_callback(lambda _, index=index: finished.append(index))
    await hold.wait_entered(2)
    hold.release()
    loaded = await asyncio.gather(*tasks)
    cached = {id(book._state.fields_cache.get("author")) for book in books}  # ty: ignore[missing-attribute]
    runs = [{id(author) for author in run} for run in loaded]
    return GatheredPrefetches(
        all_cached=all("author" in book._state.fields_cache for book in books),  # ty: ignore[unsupported-operator]
        from_first_finished=cached <= runs[finished[0]],
        results_differ=not (runs[0] & runs[1]),
    )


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


# -- one-to-ones and the loaded objects' mode -----------------------------------------------

PROFILE_ROWS = [(1, 10, "bio of ann", "")]  # author 11 has no profile


def saved_author(pk: int) -> Author:
    author = Author(pk=pk, name=f"author-{pk}", email=f"{pk}@example.com")
    author._state.adding = False
    author._state.db = ALIAS
    return author


def saved_profile(pk: int, author_id: int) -> AuthorProfile:
    profile = AuthorProfile(pk=pk, author_id=author_id, bio="", website="")
    profile._state.adding = False
    profile._state.db = ALIAS
    return profile


@dataclass(frozen=True)
class OneToOneState:
    related_pks: tuple[int | str | None, ...]  # "<missing>": not cached
    back_pointers: tuple[bool, ...]  # each loaded object's reverse cache is its instance


def _cached(obj: Any, name: str) -> Any:
    return obj._state.fields_cache.get(name, "<missing>")


def cached_relation(obj: Any, name: str) -> Any:
    """The relation cache of ``name`` on ``obj``; ``"<missing>"`` when absent."""
    return _cached(obj, name)


async def prefetch_profiles(env: CompileEnv, authors: list[Author]) -> OneToOneState:
    """Prefetch ``profile`` (the reverse one-to-one) of ``authors``; only author 10 has one."""
    env.default.queue(list(PROFILE_ROWS))
    await run_scopeless_core(prefetch_level_core(authors, "profile"))
    loaded = [_cached(author, "profile") for author in authors]
    return OneToOneState(
        tuple(getattr(profile, "pk", profile) for profile in loaded),
        tuple(
            _cached(profile, "author") is author
            for author, profile in zip(authors, loaded, strict=True)
            if isinstance(profile, AuthorProfile)
        ),
    )


async def prefetch_profile_authors(env: CompileEnv, profiles: list[AuthorProfile]) -> OneToOneState:
    """Prefetch ``author`` (the forward one-to-one) of ``profiles``."""
    env.default.queue(list(AUTHOR_ROWS))
    await run_scopeless_core(prefetch_level_core(profiles, "author"))
    loaded = [_cached(profile, "author") for profile in profiles]
    return OneToOneState(
        tuple(getattr(author, "pk", author) for author in loaded),
        tuple(
            _cached(author, "profile") is profile
            for profile, author in zip(profiles, loaded, strict=True)
            if isinstance(author, Author)
        ),
    )


async def prefetch_profiles_while_another_task_assigns(
    env: CompileEnv, authors: list[Author]
) -> tuple[AuthorProfile, list[Any]]:
    """Prefetch ``profile`` of ``authors``; while the statement is in flight another task assigns
    ``authors[0].profile``. Returns that profile and the profiles the core loaded."""
    assigned = AuthorProfile(pk=9, author_id=authors[0].pk, bio="assigned", website="")

    async def assign() -> None:
        authors[0].profile = assigned  # ty: ignore[missing-attribute] - a reverse one-to-one

    env.default.during = assign
    env.default.queue(list(PROFILE_ROWS))
    loaded = await run_scopeless_core(prefetch_level_core(authors, "profile"))
    return assigned, loaded


@dataclass(frozen=True)
class LoadedModes:
    modes: tuple[str, ...]
    shared_peers: bool  # every loaded object holds the same peers list, of all of them


async def prefetched_author_modes(env: CompileEnv, mode: Any) -> LoadedModes:
    """The modes and peers of the authors the core loads for `FETCH_ONE` books, given ``mode``."""
    env.default.queue(list(AUTHOR_ROWS))
    loaded = await run_scopeless_core(prefetch_level_core(three_books(), "author", mode=mode))
    peers = {id(author._state.peers) for author in loaded}
    members = [ref() for ref in loaded[0]._state.peers]
    return LoadedModes(
        tuple(type(author._state.fetch_mode).__name__ for author in loaded),
        len(peers) == 1 and members == loaded,
    )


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


def _drafts(count: int) -> list[Any]:
    from tests.support.afetch_unit import drafts

    return drafts(count)


def _books_deferring(attname: str) -> list[Book]:
    books = three_books()
    for book in books:
        del book.__dict__[attname]
    return books


def _comment_deferring(attname: str) -> Comment:
    comment = _saved(Comment(pk=1, content_type_id=1, object_id=10))
    del comment.__dict__[attname]
    return comment


_SINGLE_VALUED_ONLY = "only a forward foreign key or one-to-one, a reverse one-to-one and a generic"

# name -> (instances, lookup, the error `prepare_level` raises before any I/O, a part of its message)
REFUSALS: dict[str, tuple[Callable[[], list[Any]], str, str, str]] = {
    "many-valued": (
        lambda: [_saved(Author(pk=10))],
        "books",
        "NotImplementedError",
        _SINGLE_VALUED_ONLY,
    ),
    "generic-foreign-key-deferred-attname": (
        lambda: [_comment_deferring("object_id")],
        "target",
        "NotImplementedError",
        "'object_id' is deferred",
    ),
    "nested-lookup": (three_books, "author__publisher", "NotImplementedError", "nested lookup"),
    "overriding-descriptor": (
        lambda: _drafts(2),
        "writer",
        "NotImplementedError",
        "overrides get_object",
    ),
    "select-for-update-base-manager": (
        lambda: _drafts(2),
        "locked",
        "NotImplementedError",
        "select_for_update",
    ),
    "base-manager-with-prefetch-lookups": (
        lambda: [_saved(Shelf(pk=1, owner_id=2))],
        "owner",
        "NotImplementedError",
        "own prefetch_related lookups",
    ),
    "deferred-fk-attname": (
        lambda: _books_deferring("author_id"),
        "author",
        "NotImplementedError",
        "'author_id' is deferred",
    ),
    "unknown-name": (three_books, "nothing", "AttributeError", "Cannot find 'nothing'"),
    "not-a-relation": (three_books, "title", "ValueError", "does not resolve"),
    "deferred-field": (
        lambda: _books_deferring("title"),
        "title",
        "ValueError",
        "does not resolve",
    ),
}
REFUSAL_NAMES = list(REFUSALS)


@dataclass(frozen=True)
class Refusal:
    error: str | None
    message_matches: bool
    statements: int


def expected_refusal(case: str) -> Refusal:
    return Refusal(REFUSALS[case][2], True, 0)


async def refusal(env: CompileEnv, case: str) -> Refusal:
    """How prefetching the ``case`` of ``REFUSALS`` fails, and the statements it ran."""
    build, name, _, fragment = REFUSALS[case]
    outcome = await scopeless(prefetch_level_core(build(), name))
    return Refusal(
        outcome.error_type,
        fragment in str(outcome.error),
        len(env.default.statements) + len(env.other.statements),
    )

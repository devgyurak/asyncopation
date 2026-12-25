"""``aprefetch_related_objects()`` over a recording driver (#131, no database)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from django.db.models import FETCH_ONE, Prefetch  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation import aprefetch_related_objects, aq
from harness.catalog.models import Author, Book, Comment
from tests.support.afetch_unit import saved
from tests.support.engine.evaluate import CompileEnv
from tests.support.engine.prefetching import BOOK_ROWS
from tests.support.engine.scopeless import saved_author, saved_book
from tests.support.related_managers import isolated_content_type_cache


def _evaluated(authors: list[Author]) -> Any:
    queryset = Author.objects.all()
    queryset._result_cache = authors
    return queryset


def _pending() -> Any:
    queryset = Author.objects.prefetch_related("books")
    queryset._result_cache = [saved_author(10)]
    return queryset


CONTAINERS: dict[str, Callable[[list[Author]], Any]] = {
    "list": list,
    "tuple": tuple,
    "set": set,
    "frozenset": frozenset,
    "dict-view": lambda authors: {author.pk: author for author in authors}.values(),
    "evaluated-queryset": _evaluated,
}
LAZY: dict[str, Callable[[], Any]] = {
    "django": lambda: Author.objects.all(),
    "pending-prefetch": lambda: _pending(),
    "raw": lambda: Author.objects.raw("SELECT * FROM catalog_author"),
    "aq": lambda: aq(Author.objects.all()),
    "evaluated-aq": lambda: aq(_evaluated([saved_author(10)])),
}


async def books_of(env: CompileEnv, container: str) -> tuple[dict[int, list[int]], set[str]]:
    """The books per author after the call on ``container`` of two ``FETCH_ONE`` authors, and the modes of
    the books."""
    authors: list[Any] = [saved(saved_author(pk), FETCH_ONE) for pk in (10, 11)]
    env.default.queue(list(BOOK_ROWS))
    await aprefetch_related_objects(
        CONTAINERS[container](authors), Prefetch("books", Book.objects.only("title", "author"))
    )
    books = {author.pk: list(author.books.all()) for author in authors}
    modes = {type(book._state.fetch_mode).__name__ for found in books.values() for book in found}
    return {pk: [book.pk for book in found] for pk, found in books.items()}, modes


def _rekey(comment: Any) -> None:
    comment.object_id = 2


def _defer_type(comment: Any) -> None:
    del comment.__dict__["content_type_id"]


CACHED: dict[str, Callable[[Any], None]] = {
    "matching": lambda comment: None,
    "stale": _rekey,
    "deferred-type": _defer_type,
}


async def through_a_cached_target(
    env: CompileEnv, state: str = "matching", rows: tuple[Any, ...] = ((9, "catalog", "book"),)
) -> tuple[int, int]:
    """Descend through a generic foreign key whose target is cached, on a cold ContentType cache that the
    query answers with ``rows``: the pk of the target's author and the number of statements."""
    comment: Any = saved(Comment(pk=1, content_type_id=9, object_id=1, body="b"))
    book: Any = saved(saved_book(1, 10))
    book._state.fields_cache["author"] = saved_author(10)
    comment._state.fields_cache["target"] = book
    CACHED[state](comment)
    env.default.queue(list(rows))
    with isolated_content_type_cache():
        await aprefetch_related_objects([comment], "target__author")
        target: Any = comment.target
    return target.author.pk, env.default.statement_calls

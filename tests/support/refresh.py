"""``arefresh_from_db()`` beside Django's ``refresh_from_db()`` (ADR-0019) over the seed, which nothing here
changes: the instance is what differs from its row."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.models import Model

from asyncopation import AsyncModel, aq, arefresh_from_db, async_atomic
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation._django.refresh import refresh_queryset
from harness.catalog.models import (
    Author,
    Book,
    BookEdition,
    Comment,
    FieldZoo,
    Restaurant,
)
from tests.support.afetch_differential import async_statements, sync_statements
from tests.support.seeded import in_sync


@dataclass
class Refresh:
    obj: Any
    options: dict[str, Any] = field(default_factory=dict)


def _changed(obj: Any, **values: Any) -> Any:
    for name, value in values.items():
        setattr(obj, name, value)
    return obj


def _book(**values: Any) -> Any:
    return _changed(Book.objects.get(title="book-0"), **values)


def _book_with_a_stale_author() -> Any:
    book = Book.objects.select_related("author").get(title="book-0")
    other = Author.objects.exclude(pk=book.author_id).earliest("pk")
    return _changed(book, author=other)


def _comment_of_another_connection() -> Any:
    comment = _comment_with_its_target()
    comment._state.db = None
    return comment


def _author_with_caches() -> Any:
    author: Any = (
        Author.objects.select_related("profile").prefetch_related("books").get(name="author-0")
    )
    return _changed(author, name="changed")


def _comment_with_its_target() -> Any:
    comment: Any = Comment.objects.order_by("pk").first()
    assert comment.target is not None
    return _changed(comment, body="changed")


CASES: dict[str, Callable[[], Refresh]] = {
    "everything": lambda: Refresh(_book(title="changed", pages=-1, metadata=None)),
    "every-type": lambda: Refresh(
        _changed(FieldZoo.objects.earliest("pk"), decimal=None, datetime=None)
    ),
    "one-field": lambda: Refresh(_book(title="changed", pages=-1), {"fields": ["title"]}),
    "fields-as-a-generator": lambda: Refresh(
        _book(title="changed", pages=-1), {"fields": (name for name in ("title", "pages"))}
    ),
    "a-foreign-key-by-name": lambda: Refresh(_book_with_a_stale_author(), {"fields": ["author"]}),
    "a-foreign-key-by-column": lambda: Refresh(
        _book_with_a_stale_author(), {"fields": ["author_id"]}
    ),
    "a-stale-foreign-key": lambda: Refresh(_book_with_a_stale_author()),
    "a-cached-foreign-key": lambda: Refresh(
        Book.objects.select_related("author").get(title="book-0")
    ),
    "another-field-keeps-the-stale-foreign-key": lambda: Refresh(
        _book_with_a_stale_author(), {"fields": ["title"]}
    ),
    "deferred-fields-stay-deferred": lambda: Refresh(
        _changed(Book.objects.only("title").get(title="book-0"), title="changed")
    ),
    "a-deferred-field": lambda: Refresh(
        Book.objects.only("title").get(title="book-0"), {"fields": ["pages"]}
    ),
    "caches-of-relations": lambda: Refresh(_author_with_caches()),
    "a-prefetched-relation": lambda: Refresh(_author_with_caches(), {"fields": ["books"]}),
    "a-prefetched-relation-and-a-field": lambda: Refresh(
        _author_with_caches(), {"fields": ["books", "name"]}
    ),
    "a-field-keeps-the-caches": lambda: Refresh(_author_with_caches(), {"fields": ["name"]}),
    "a-reverse-one-to-one": lambda: Refresh(_author_with_caches(), {"fields": ["profile"]}),
    "a-generic-relation": lambda: Refresh(_comment_with_its_target()),
    "a-field-keeps-the-generic-relation": lambda: Refresh(
        _comment_with_its_target(), {"fields": ["body"]}
    ),
    "the-alias-is-set": lambda: Refresh(_comment_of_another_connection()),
    "a-generic-relation-by-name": lambda: Refresh(
        _comment_with_its_target(), {"fields": ["target"]}
    ),
    "a-child-table": lambda: Refresh(
        _changed(Restaurant.objects.earliest("pk"), name="changed", seats=-1)
    ),
    "a-composite-key": lambda: Refresh(
        _changed(BookEdition.objects.order_by("pk")[0], isbn="changed")
    ),
    "from-a-queryset": lambda: Refresh(
        _book(title="changed"), {"from_queryset": Book.objects.select_related("author")}
    ),
    "from-a-queryset-with-a-prefetch": lambda: Refresh(
        _author_with_caches(), {"from_queryset": Author.objects.prefetch_related("books")}
    ),
    "from-a-queryset-without-the-row": lambda: Refresh(
        _book(), {"from_queryset": Book.objects.filter(title="other")}
    ),
    "from-a-manager-and-an-alias": lambda: Refresh(
        _book(title="changed"), {"from_queryset": Book.objects, "using": "default"}
    ),
    "an-alias": lambda: Refresh(_book(title="changed"), {"using": "default"}),
    "no-fields": lambda: Refresh(_book(title="changed"), {"fields": []}),
    "a-lookup": lambda: Refresh(_book(), {"fields": ["author__name"]}),
    "an-unknown-field": lambda: Refresh(_book(), {"fields": ["nothing"]}),
    "a-row-that-is-gone": lambda: Refresh(_book(pk=-1)),
    "an-unsaved-instance": lambda: Refresh(Book(title="new")),
}
CASE_NAMES = sorted(CASES)
RAISING = {
    "a-lookup": "ValueError",
    "an-unknown-field": "FieldDoesNotExist",
    "a-row-that-is-gone": "DoesNotExist",
    "an-unsaved-instance": "DoesNotExist",
    "from-a-queryset-without-the-row": "DoesNotExist",
}


@dataclass(frozen=True)
class Side:
    error: tuple[str, str] | None
    values: dict[str, Any]
    related: dict[str, Any]
    prefetched: list[str] | None
    db: str | None
    statements: Any


def _key(value: Any) -> Any:
    return (type(value).__name__, value.pk) if isinstance(value, Model) else value


def _side(obj: Any, error: Exception | None, statements: Any) -> Side:
    prefetched = vars(obj).get("_prefetched_objects_cache")
    return Side(
        None if error is None else (type(error).__name__, str(error)),
        {k: v for k, v in vars(obj).items() if not k.startswith("_")},
        {name: _key(value) for name, value in obj._state.fields_cache.items()},
        None if prefetched is None else sorted(prefetched),
        obj._state.db,
        statements,
    )


def _django_s(name: str) -> Side:
    connection.ensure_connection()  # its own statements are not part of the comparison
    refresh = CASES[name]()
    error = None
    with sync_statements() as statements:
        try:
            refresh.obj.refresh_from_db(**refresh.options)
        except Exception as raised:
            error = raised
    return _side(refresh.obj, error, statements)


OURS: dict[str, Any] = {
    "function": arefresh_from_db,
    "method": vars(AsyncModel)["arefresh_from_db"],
}


async def compare(name: str, how: str) -> tuple[Side, Side]:
    """Case ``name`` through Django's method and through ours."""
    await in_sync(lambda: ContentType.objects.get_for_models(Author, Book))
    django_s = await in_sync(lambda: _django_s(name))
    refresh = await in_sync(CASES[name])
    error = None
    with async_statements() as statements:
        try:
            await OURS[how](refresh.obj, **refresh.options)
        except Exception as raised:
            error = raised
    return django_s, _side(refresh.obj, error, statements)


def alias_of_the_query(using: str | None, from_queryset: Any) -> str:
    """The alias the refresh of a row of `default` reads from."""
    book = Book(pk=1)
    queryset, _fields = refresh_queryset(book, using, None, from_queryset)
    return queryset.db


async def from_an_aq_queryset() -> tuple[str, Any]:
    """The title after a refresh through ``aq()``, and the fetch mode of the author it brought."""
    book = await in_sync(lambda: _book(title="changed"))
    await arefresh_from_db(book, from_queryset=aq(Book.objects.select_related("author")))
    return book.title, book.author._state.fetch_mode is FETCH_RAISE_PEERS


async def from_the_async_manager() -> str:
    """The title after a refresh through ``Book.aobjects``."""
    book = await in_sync(lambda: _book(title="changed"))
    await arefresh_from_db(book, from_queryset=Book.aobjects)
    return book.title


async def error_of_an_unknown_alias(how: str) -> tuple[Any, Any]:
    """Django's error and ours of a refresh from an alias that is not configured."""
    book = await in_sync(_book)

    def django_s() -> Any:
        try:
            book.refresh_from_db(using="nowhere")
        except Exception as raised:
            return type(raised), str(raised)
        return None

    expected = await in_sync(django_s)
    try:
        await OURS[how](book, using="nowhere")
    except Exception as raised:
        return expected, (type(raised), str(raised))
    return expected, None


async def locking_in_a_block() -> tuple[str, bool]:
    """The title after a refresh that locks the row, and whether the statement says so."""
    book = await in_sync(lambda: _book(title="changed"))
    with async_statements() as statements:
        async with async_atomic():
            await arefresh_from_db(book, from_queryset=Book.objects.select_for_update())
    return book.title, "FOR UPDATE" in str(statements)

"""Reads whose result or error is particular to Oracle, on the server (ADR-0024 Decisions 10 and 11)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.db import connection
from django.db.models import (
    FETCH_PEERS,  # ty: ignore[missing-module-member] - missing from django-types
    Count,
    F,
    Field,
    QuerySet,
)
from django.db.models.expressions import RawSQL
from django.db.models.functions import JSONObject

from asyncopation import afetch, aq
from asyncopation.connection.executor import pin
from harness.catalog.models import (
    Author,
    AuthorProfile,
    Book,
    BookEdition,
    Comment,
    FieldZoo,
    Passport,
    Publisher,
    Tag,
)
from tests.support.declared import Query
from tests.support.read_api import Pair, Reading, async_reading, sync_reading
from tests.support.seeded import in_sync

LONG = "long-"
LAST = "behind-the-first-list"
MORE_THAN_A_LIST = 1001


def many_authors_with_a_book() -> None:
    """More authors than one list takes keys, each with one book."""
    Author.objects.bulk_create(
        Author(name=f"{LONG}{n}", email=f"{LONG}{n}@example.com") for n in range(MORE_THAN_A_LIST)
    )
    Book.objects.bulk_create(
        Book(title=author.name, author=author, price=1, pages=1)
        for author in Author.objects.filter(name__startswith=LONG).order_by("pk")
    )
    last = Author.objects.filter(name__startswith=LONG).latest("pk")
    AuthorProfile.objects.create(author=last, bio=LAST)
    Book.objects.get(author=last).tags.add(Tag.objects.create(name=LAST))


def long_books(*lookups: str) -> QuerySet[Any]:
    return Book.objects.filter(title__startswith=LONG).prefetch_related(*lookups)


def long_authors(*lookups: str) -> QuerySet[Any]:
    return Author.objects.filter(name__startswith=LONG).prefetch_related(*lookups)


async def relations_of_the_last_author() -> tuple[str, list[str]]:
    """The profile, and the tags of the book, of the author whose key is not among the first 1000."""
    authors = await aq(long_authors("profile", "books__tags").order_by("pk")).alist()
    (book,) = authors[-1].books.all()
    return authors[-1].profile.bio, [tag.name for tag in book.tags.all()]


def books_by_pages() -> QuerySet[Any]:
    """Filtered by more values than one list takes: Django splits the list of a plain column itself."""
    return Book.objects.filter(pages__in=list(range(MORE_THAN_A_LIST)))


@dataclass(frozen=True)
class Loaded:
    books: int
    with_their_author: int
    queries: int


def _loaded(reading: Reading, books: list[Any]) -> Loaded:
    own = sum(book.title == book.author.name for book in books)
    return Loaded(len(books), own, reading.queries[0][1])


async def forward_prefetch() -> Loaded:
    """The books with their authors, loaded by more keys than one list takes."""
    books: list[Any] = []

    async def read() -> None:
        books.extend(await aq(long_books("author")).alist())

    return _loaded(await async_reading(read), books)


async def fetch_of_the_peers() -> Loaded:
    """The author of one book, and so those of all books that were read with it."""
    books: list[Any] = []

    async def read() -> None:
        books.extend(await aq(long_books().fetch_mode(FETCH_PEERS)).alist())  # ty: ignore[missing-attribute] - missing from django-types
        await afetch(books[0], "author")

    return _loaded(await async_reading(read), books)


async def django_s_forward_prefetch() -> Reading:
    return await sync_reading(lambda: len(long_books("author")))


# ------------------------------------------------------------------ what Oracle or Django refuses
_DATABASE, _DJANGO = "django.db.utils.DatabaseError", "django.db.utils.NotSupportedError"


def many_edition_keys() -> list[tuple[int, int]]:
    """More composite keys than one list takes: those of all editions, and as many as are missing of none."""
    keys = [edition.pk for edition in BookEdition.objects.order_by("pk")]
    return keys + [(-n, 1) for n in range(1, MORE_THAN_A_LIST + 1 - len(keys))]


# An NCLOB has no order and no equality.
REFUSED_TEXTS: dict[str, Callable[[], QuerySet[Any]]] = {
    "distinct": lambda: Comment.objects.order_by().values("body").distinct(),
    "grouped": lambda: Comment.objects.annotate(n=Count("content_type")),
    "union": lambda: Comment.objects.order_by().union(Comment.objects.order_by()),
    "ordered": lambda: Comment.objects.order_by("body"),
}
REFUSED: dict[str, Callable[[], QuerySet[Any]]] = {
    "distinct-count-beside-a-value-in-the-group": lambda: Book.objects.only("title").annotate(
        double_pages=F("pages") * 2, n_tags=Count("tags", distinct=True)
    ),
    "union-of-ordered-parts": lambda: Tag.objects.filter(pk=1).union(Tag.objects.filter(pk=2)),
    "comparison-with-a-long-text": lambda: FieldZoo.objects.filter(text="zero"),
    "json-contains": lambda: FieldZoo.objects.filter(json__contains={"a": 1}),
    "json-contained-by": lambda: FieldZoo.objects.filter(json__contained_by={"a": 1}),
    "distinct-on": lambda: Book.objects.order_by("title").distinct("title"),
}
REFUSED_WITH: dict[str, tuple[str, str]] = {
    "distinct-count-beside-a-value-in-the-group": (_DATABASE, "ORA-00979"),
    "union-of-ordered-parts": (_DATABASE, "ORA-00907"),
    "comparison-with-a-long-text": (_DATABASE, "ORA-"),
    "json-contains": (_DJANGO, "contains lookup is not supported"),
    "json-contained-by": (_DJANGO, "contained_by lookup is not supported"),
    "distinct-on": (_DJANGO, "DISTINCT ON fields is not supported"),
}


def sliced_lock() -> QuerySet[Any]:
    return Book.objects.select_for_update().order_by("pk")[:1]


# ------------------------------------------------------------------ an empty string is NULL
def rows_without_a_text() -> None:
    """Rows with NULL where a text would be, and rows without the related object."""
    publisher = Publisher.objects.create(name="", country="")
    author = Author.objects.create(name="", email="nobody@example.com", publisher=publisher)
    Author.objects.create(name="alone", email="alone@example.com")
    Book.objects.create(title="", author=author, price=1, pages=1)


_TITLES = ({"value": "book-1"}, {"value": ""}, {"value": "book-2"})
_NAMES = ({"value": "publisher-1"}, {"value": ""}, {"value": "publisher-2"})
EMPTY_STRINGS: dict[str, Query] = {
    "column": Query(lambda v: Book.objects.filter(title=v("value")), _TITLES, 1),
    "negated-column": Query(lambda v: Book.objects.exclude(title=v("value")), _TITLES, 1),
    "missing-relation": Query(lambda v: Author.objects.filter(publisher__name=v("value")), _NAMES, 1),
    "negated-missing-relation": Query(
        lambda v: Author.objects.exclude(publisher__name=v("value")), _NAMES, 1
    ),
    "relation-behind-a-relation": Query(
        lambda v: Book.objects.filter(author__publisher__name=v("value")), _NAMES, 1
    ),
    "reverse-relation": Query(lambda v: Author.objects.filter(books__title=v("value")), _TITLES, 1),
    "two-columns": Query(
        lambda v: Book.objects.exclude(title=v("value"), author__name=v("value")), _TITLES, 1
    ),
    "key": Query(
        lambda v: Passport.objects.exclude(author=v("value")),
        ({"value": "author-0@example.com"}, {"value": ""}, {"value": "author-3@example.com"}),
        1,
    ),
}  # fmt: skip
COMPARED_TEXT = Query(
    lambda v: FieldZoo.objects.filter(text=v("value")), ({"value": "zero"}, {"value": "one"}), 1
)
REFUSED_EMPTY_STRINGS: dict[str, Query] = {
    "negated-beside-an-annotation": Query(
        lambda v: Book.objects.annotate(n=Count("tags")).exclude(title=v("value")), _TITLES, 0
    ),
    "missing-relation-beside-an-annotation": Query(
        lambda v: Author.objects.annotate(n=Count("books")).filter(publisher__name=v("value")),
        _NAMES,
        0,
    ),
}


async def refused_empty_string(query: Query) -> Reading:
    return await async_reading(lambda: query.declared().alist(value=""))


# ------------------------------------------------------------------ an empty text or file that is no NULL
def store_empty_lobs() -> None:
    """Django stores NULL for an empty text. Another program may store an empty one."""
    with connection.cursor() as cursor:
        cursor.execute(
            'UPDATE "CATALOG_FIELDZOO" SET "TEXT" = EMPTY_CLOB(), "BINARY" = EMPTY_BLOB()'
        )


async def stored_text_and_binary() -> set[Any]:
    return set(await aq(FieldZoo.objects.values_list("text", "binary")).alist())


async def empty_lobs() -> Pair:
    sync = await sync_reading(lambda: list(FieldZoo.objects.order_by("pk")))
    return Pair(sync, await async_reading(aq(FieldZoo.objects.order_by("pk")).alist))


_LOBS_OF_THE_PROJECT = 'SELECT "ID", EMPTY_CLOB() AS written, EMPTY_BLOB() AS sent, "TEXT" AS copied FROM "CATALOG_FIELDZOO" ORDER BY "ID"'


async def empty_lobs_that_are_no_field() -> tuple[list[Any], list[Any]]:
    """Columns of `raw()` that belong to no field, by Django and by us: no converter of a field has seen them."""
    return await _raw_values(_LOBS_OF_THE_PROJECT, "written", "sent", "copied")


async def lobs_that_are_no_field() -> tuple[list[Any], list[Any]]:
    statement = """SELECT "ID", TO_NCLOB('text') AS written, TO_BLOB(HEXTORAW('00FF')) AS sent
        FROM "CATALOG_FIELDZOO" ORDER BY "ID\""""
    return await _raw_values(statement, "written", "sent")


async def _raw_values(statement: str, *columns: str) -> tuple[list[Any], list[Any]]:
    def of(rows: Any) -> list[Any]:
        return [tuple(_type_and_value(getattr(row, name)) for name in columns) for row in rows]

    django_s = await in_sync(lambda: of(FieldZoo.objects.raw(statement)))
    return django_s, of(await aq(FieldZoo.objects).raw(statement).alist())


def json_objects() -> QuerySet[Any]:
    """A JSON object that the server makes from two columns, as a CLOB."""
    made = JSONObject(title="title", pages="pages")
    return Book.objects.order_by("pk").values_list(made, flat=True)


async def json_objects_by(way: str) -> list[Any]:
    """The JSON objects, read in one of three ways."""
    if way == "aiterator":
        return [made async for made in aq(json_objects()).aiterator(chunk_size=2)]
    if way == "values":
        rows = Book.objects.order_by("pk").values(obj=JSONObject(title="title", pages="pages"))
        return [row["obj"] for row in await aq(rows).alist()]
    return await aq(json_objects()).alist()


def json_objects_made_here() -> list[Any]:
    return list(Book.objects.order_by("pk").values("title", "pages"))


async def lobs_of_an_expression(sql: str, field: Field) -> tuple[list[Any], list[Any]]:
    """The values of an expression, by Django and by us."""

    def rows() -> QuerySet[Any]:
        value = RawSQL(sql, (), output_field=field)
        return FieldZoo.objects.order_by("pk").annotate(lob=value).values_list("lob", flat=True)

    django_s = await in_sync(lambda: [_type_and_value(value) for value in rows()])
    return django_s, [_type_and_value(value) for value in await aq(rows()).alist()]


def _type_and_value(value: Any) -> tuple[str, Any]:
    """A LOB has to be read while Django's connection is open."""
    return type(value).__name__, value.read() if hasattr(value, "read") else value


# ------------------------------------------------------------------ a cancelled read that computes
_ROWS = "(SELECT LEVEL n FROM DUAL CONNECT BY LEVEL <= 5000)"
_COMPUTE = (
    f'SELECT 1 AS "ID", SUM(MOD(a.n * b.n, 7)) AS answer FROM {_ROWS} a, {_ROWS} b, {_ROWS} c'
)
_SESSION = """SELECT 1 AS "ID", SYS_CONTEXT('USERENV', 'SESSIONID') AS answer FROM DUAL"""


async def _answer(statement: str) -> Any:
    (row,) = await aq(Author.objects).raw(statement).alist()
    return row.answer


async def sessions_around_a_cancelled_computation_in_a_pin() -> tuple[bool, str, str]:
    """Whether a read that computes was cut off, and the session of the pin before it and after it."""
    async with pin("default"):
        before = await _answer(_SESSION)
        try:
            async with asyncio.timeout(0.5):
                await _answer(_COMPUTE)
        except TimeoutError:
            return True, before, await _answer(_SESSION)
        return False, before, before

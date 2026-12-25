"""``raw()`` against Django's on the harness catalog (#130): rows, errors and statements. Every function
observes and returns; the tests assert."""

from __future__ import annotations

import asyncio
import copy
import datetime
import pickle
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from django.db.models import Prefetch
from django.db.models.query import RawQuerySet

from asyncopation import AFETCH_PEERS, afetch, aq, async_atomic
from harness.catalog.models import Author, Book, BookEdition, FieldZoo, Restaurant
from tests.support.prefetch_trio import Statements, _async_statements, _sync_statements, in_sync
from tests.support.snapshot import snapshot_row

BOOKS = "SELECT * FROM catalog_book ORDER BY id"


@dataclass(frozen=True)
class Case:
    source: Callable[[], Any]
    """The manager or QuerySet ``raw()`` is called on."""
    sql: str
    params: Any = ()
    translations: dict[str, str] | None = None
    lookups: Callable[[], tuple[Any, ...]] = tuple

    def django(self) -> Any:
        found = self.source().raw(self.sql, self.params, self.translations)
        return found.prefetch_related(*self.lookups())

    def ours(self) -> Any:
        found = aq(self.source()).raw(self.sql, self.params, self.translations)
        return found.prefetch_related(*self.lookups())


def _books(sql: str, params: Any = (), **options: Any) -> Case:
    return Case(lambda: Book.objects, sql, params, **options)


ROWS: dict[str, Case] = {
    "every-column": _books(BOOKS),
    "some-columns": _books("SELECT id, title FROM catalog_book ORDER BY id"),
    "the-key-alone": _books("SELECT id FROM catalog_book ORDER BY id"),
    "columns-in-another-order": _books(
        "SELECT pages, title, author_id, id FROM catalog_book ORDER BY id"
    ),
    "a-column-twice": _books("SELECT id, title, title FROM catalog_book ORDER BY id"),
    "annotations": _books(
        "SELECT id, title, pages * 2 AS twice, 'x' AS letter FROM catalog_book ORDER BY id"
    ),
    "a-join": _books(
        "SELECT b.*, a.name AS author_name FROM catalog_book b"
        " JOIN catalog_author a ON a.id = b.author_id ORDER BY b.id"
    ),
    "translations": _books(
        "SELECT id, title AS t FROM catalog_book ORDER BY id",
        translations={"t": "title", "no_such_column": "pages"},
    ),
    "list-parameters": _books(
        "SELECT * FROM catalog_book WHERE pages > %s AND published = %s ORDER BY id", [100, True]
    ),
    "named-parameters": _books(
        "SELECT * FROM catalog_book WHERE pages > %(low)s AND pages <> %(low)s ORDER BY id",
        {"low": 100},
    ),
    "a-datetime-and-a-decimal": _books(
        "SELECT * FROM catalog_book WHERE published_at > %s AND price > %s ORDER BY id",
        (datetime.datetime(2001, 1, 1, 12, tzinfo=datetime.UTC), Decimal("1.50")),
    ),
    "a-date": Case(
        lambda: BookEdition.objects,
        "SELECT * FROM catalog_bookedition WHERE released > %s ORDER BY book_id, number",
        (datetime.date(2001, 1, 1),),
    ),
    "a-percent-sign-without-parameters": _books(
        "SELECT * FROM catalog_book WHERE title LIKE '%' ORDER BY id", None
    ),
    "a-percent-sign-with-parameters": _books(
        "SELECT * FROM catalog_book WHERE title LIKE '%%' AND pages > %s ORDER BY id", (1,)
    ),
    "every-field-type": Case(
        lambda: FieldZoo.objects, "SELECT * FROM catalog_fieldzoo ORDER BY id"
    ),
    "a-composite-key": Case(
        lambda: BookEdition.objects,
        "SELECT * FROM catalog_bookedition ORDER BY book_id, number",
    ),
    "a-child-model": Case(
        lambda: Restaurant.objects,
        "SELECT p.*, r.* FROM catalog_restaurant r"
        " JOIN catalog_place p ON p.id = r.place_ptr_id ORDER BY p.id",
    ),
    "a-prefetch": Case(
        lambda: Author.objects,
        "SELECT * FROM catalog_author ORDER BY id",
        lookups=lambda: ("books__tags", "profile"),
    ),
    "a-prefetch-object": Case(
        lambda: Author.objects,
        "SELECT id, name FROM catalog_author ORDER BY id",
        lookups=lambda: (Prefetch("books", Book.objects.order_by("-pages"), to_attr="long"),),
    ),
    "a-prefetch-of-the-queryset": Case(
        lambda: Author.objects.prefetch_related("books"),
        "SELECT * FROM catalog_author ORDER BY id",
    ),
    "a-prefetch-taken-back": Case(
        lambda: Author.objects.prefetch_related("books"),
        "SELECT * FROM catalog_author ORDER BY id",
        lookups=lambda: (None,),
    ),
}
OTHERS: dict[str, Case] = {
    "no-rows": _books("SELECT * FROM catalog_book WHERE id = -1"),
    "without-the-key": _books("SELECT title FROM catalog_book ORDER BY id"),
    "without-the-key-and-rows": _books("SELECT title FROM catalog_book WHERE id = -1"),
    "half-a-composite-key": Case(
        lambda: BookEdition.objects, "SELECT book_id, isbn FROM catalog_bookedition"
    ),
    "no-such-table": _books("SELECT * FROM no_such_table"),
    "a-statement-without-rows": _books("UPDATE catalog_book SET pages = 1 WHERE id = -1"),
    "a-missing-parameter": _books("SELECT * FROM catalog_book WHERE id = %s AND id = %s", (1,)),
}
CASES = ROWS | OTHERS


@dataclass(frozen=True)
class Outcome:
    rows: list[Any]
    error: str | None
    statements: Statements


async def compared(name: str) -> tuple[Outcome, Outcome]:
    """Our outcome and Django's."""
    case = CASES[name]

    def django() -> Outcome:
        with _sync_statements() as log:
            try:
                rows = [snapshot_row(row) for row in case.django()]
            except Exception as exc:
                return Outcome([], type(exc).__name__, log)
        return Outcome(rows, None, log)

    expected = await in_sync(django)
    with _async_statements() as log:
        try:
            rows = [snapshot_row(row) for row in await case.ours().alist()]
        except Exception as exc:
            return Outcome([], type(exc).__name__, log), expected
    return Outcome(rows, None, log), expected


async def _pks(found: Any) -> list[Any]:
    return [book.pk for book in await found.alist()]


async def entries() -> dict[str, list[Any]]:
    """The pks each way to a raw query answers, and Django's."""
    django = await in_sync(lambda: [book.pk for book in Book.objects.raw(BOOKS)])
    async with async_atomic():
        in_block = await _pks(aq(Book.objects).raw(BOOKS))
    return {
        "django": django,
        "manager": await _pks(aq(Book.objects).raw(BOOKS)),
        "queryset": await _pks(aq(Book.objects.all()).raw(BOOKS)),
        "aobjects": await _pks(Book.aobjects.raw(BOOKS)),
        "a-raw-queryset": await _pks(aq(Book.objects.raw(BOOKS))),
        "using": await _pks(aq(Book.objects).raw(BOOKS).using("default")),
        "async-for": [book.pk async for book in aq(Book.objects).raw(BOOKS)],
        "in-a-block": in_block,
    }


async def peers_of_a_raw_query() -> tuple[str, int, set[str]]:
    """Of rows without their author: what reading it raises, the statements ``afetch()`` needs for the
    authors of all of them, and the errors of reading them afterwards."""
    books = await aq(Book.objects).raw("SELECT id, author_id, title FROM catalog_book").alist()
    blocked = _read(books[0], "author")
    with _async_statements() as log:
        await afetch(books[0], "author", mode=AFETCH_PEERS)
    return blocked, len(log), {_read(book, "author") for book in books}


async def deferred_column() -> tuple[str, bool]:
    """What reading a column the statement left out raises, and whether ``afetch()`` loads it."""
    book = (await aq(Book.objects).raw("SELECT id FROM catalog_book ORDER BY id").alist())[0]
    blocked = _read(book, "title")
    return blocked, isinstance(await afetch(book, "title"), str)


def _read(obj: Any, name: str) -> str:
    try:
        getattr(obj, name)
    except Exception as exc:
        return type(exc).__name__
    return "read"


async def evaluated_twice() -> tuple[bool, int]:
    """Whether a second ``alist()`` answers the same objects, and the statements of both."""
    books = aq(Book.objects).raw(BOOKS)
    with _async_statements() as log:
        first, second = await books.alist(), await books.alist()
    return all(a is b for a, b in zip(first, second, strict=True)), len(log)


async def evaluated_at_once() -> bool:
    """Whether two concurrent ``alist()`` share their objects."""
    books = aq(Author.objects).raw("SELECT * FROM catalog_author").prefetch_related("books")
    first, second = await asyncio.gather(books.alist(), books.alist())
    return all(a is b for a, b in zip(first, second, strict=True))


class OwnRawQuerySet(RawQuerySet):
    """A subclass: its overrides would be bypassed."""


def raw_books() -> Any:
    return aq(Book.objects).raw(BOOKS)


REFUSED: dict[str, Callable[[], Any]] = {
    "for": lambda: list(raw_books()),
    "iterator": lambda: raw_books().iterator(),
    "len": lambda: len(raw_books()),
    "bool": lambda: bool(raw_books()),
    "index": lambda: raw_books()[0],
    "columns": lambda: raw_books().columns,
    "pickle": lambda: pickle.dumps(raw_books()),
    "copy": lambda: copy.copy(raw_books()),
}


def own_raw_queryset() -> Any:
    return OwnRawQuerySet(BOOKS, model=Book)

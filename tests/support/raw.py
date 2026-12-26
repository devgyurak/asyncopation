"""``raw()`` against Django's on the harness catalog (#130): rows, errors and statements. Every function
observes and returns; the tests assert."""

from __future__ import annotations

import asyncio
import copy
import datetime
import pickle
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from django.db import connection
from django.db.models import Prefetch
from django.db.models.query import RawQuerySet
from django.db.models.sql.query import RawQuery

from asyncopation import AFETCH_PEERS, afetch, aq, async_atomic, intercept
from asyncopation.testing import ExecResult
from harness.catalog.models import Author, Book, BookEdition, FieldZoo, Restaurant
from tests.support.legacy_models import CurrentNoneBook, LegacyFromDbBook, LegacyNoneBook
from tests.support.manager_models import BlockedItem
from tests.support.prefetch_trio import Statements, _async_statements, _sync_statements, in_sync
from tests.support.snapshot import snapshot_row

NUMBER = connection.ops.quote_name("number")  # a reserved word on Oracle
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
    "a-named-datetime": _books(
        "SELECT * FROM catalog_book WHERE published_at > %(since)s AND price > %(price)s ORDER BY id",
        {
            "since": datetime.datetime(2001, 1, 1, 12, tzinfo=datetime.UTC),
            "price": Decimal("1.50"),
        },
    ),
    "columns-of-other-types": _books(
        "SELECT id, CAST(published_at AS DATE) AS day, price * 2 AS twice, NULL AS nothing, 0.5 AS half"
        " FROM catalog_book ORDER BY id"
    ),
    "a-date": Case(
        lambda: BookEdition.objects,
        f"SELECT * FROM catalog_bookedition WHERE released > %s ORDER BY book_id, {NUMBER}",
        (datetime.date(2001, 1, 1),),
    ),
    "a-percent-sign-without-parameters": _books(
        "SELECT * FROM catalog_book WHERE title LIKE '%' ORDER BY id", None
    ),
    "a-percent-sign-and-no-parameter": _books(
        "SELECT * FROM catalog_book WHERE title LIKE '%%' ORDER BY id"
    ),
    "an-annotation-twice": _books(
        "SELECT id, pages AS n, pages * 2 AS n FROM catalog_book ORDER BY id"
    ),
    "a-column-in-capitals": _books("SELECT id, pages AS PAGES FROM catalog_book ORDER BY id"),
    "a-percent-sign-with-parameters": _books(
        "SELECT * FROM catalog_book WHERE title LIKE '%%' AND pages > %s ORDER BY id", (1,)
    ),
    "every-field-type": Case(
        lambda: FieldZoo.objects, "SELECT * FROM catalog_fieldzoo ORDER BY id"
    ),
    "a-composite-key": Case(
        lambda: BookEdition.objects,
        f"SELECT * FROM catalog_bookedition ORDER BY book_id, {NUMBER}",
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
RETURNING = Case(
    lambda: Book.objects,
    "UPDATE catalog_book SET pages = pages + 1"
    " WHERE id = (SELECT MIN(id) FROM catalog_book) RETURNING id, title",
)
"""PostgreSQL only."""
DELETE_RETURNING = _books("DELETE FROM catalog_review WHERE id = -1 RETURNING id")
"""PostgreSQL and MariaDB. The names of the columns come without a row."""
CASES_RETURNING = {"update": RETURNING, "delete": DELETE_RETURNING}


@dataclass(frozen=True)
class Outcome:
    rows: list[Any]
    error: str | None
    statements: Statements


async def compared(name: str) -> tuple[Outcome, Outcome]:
    """Our outcome and Django's."""
    case = (CASES | CASES_RETURNING)[name]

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


class OwnRawQuery(RawQuery):
    """The same."""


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


def _with_own_query() -> Any:
    query: Any = OwnRawQuery(BOOKS, "default")
    return RawQuerySet(BOOKS, model=Book, query=query)


SUBCLASSES: dict[str, Callable[[], Any]] = {
    "OwnRawQuerySet": lambda: OwnRawQuerySet(BOOKS, model=Book),
    "OwnRawQuery": _with_own_query,
}
AS_A_VALUE: dict[str, Callable[[], Any]] = {
    "filter": lambda: aq(Book.objects).filter(pk__in=raw_books()),
    "a-relation": lambda: aq(BookEdition.objects).filter(book__in=raw_books()),
    "exclude": lambda: aq(Book.objects).exclude(pk__in=raw_books()),
    "aobjects": lambda: Book.aobjects.filter(pk__in=raw_books()),
}


# -- on the recording driver ----------------------------------------------------------------------------
TWO = ExecResult(rowcount=2, rows=[(1, "a"), (2, "b")], columns=("id", "title"))


def _two() -> Any:
    return aq(Book.objects).raw("SELECT id, title FROM catalog_book")


async def answered_with(env: Any, answer: ExecResult) -> str:
    """The message of the error."""
    env.default.queue(answer)
    try:
        await _two().alist()
    except TypeError as exc:
        return str(exc)
    return "no error"


async def _no_writes(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
    """The interceptor of the guide."""
    if context["method"] == "fetch_all" or sql.lstrip().upper().startswith("SELECT"):
        return await execute(sql, params, many, context)
    return ExecResult(rowcount=0)


async def _two_books(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
    return TWO


INTERCEPTORS = {"the-one-of-the-guide": _no_writes, "one-that-answers": _two_books}


async def intercepted(env: Any, name: str) -> list[str]:
    env.default.queue(TWO)
    with intercept(INTERCEPTORS[name]):
        return [book.title for book in await _two().alist()]


async def after_a_failed_prefetch(env: Any) -> tuple[bool, list[str], int]:
    """Whether the prefetch failed, the titles of the next call, and how often the statement ran."""
    books = _two().prefetch_related("editions")
    env.default.queue(TWO, RuntimeError("the prefetch"), [])
    failed = await _failure(books.alist())
    titles = [book.title for book in await books.alist()]
    ran = [one for one in env.default.statements if one.sql == books.raw_query]
    return failed == "RuntimeError", titles, len(ran)


async def after_a_cancellation(env: Any) -> tuple[bool, bool, list[str]]:
    """Whether the call was cancelled, whether it left rows, and the titles of the next call."""
    books = _two()
    env.default.queue(TWO, TWO)
    held = env.default.hold_statements()
    task = asyncio.ensure_future(books.alist())
    await held.wait_entered()
    task.cancel()
    (outcome,) = await asyncio.gather(task, return_exceptions=True)
    left = books.queryset._result_cache is not None
    env.default.hold_statements().release()
    return (
        isinstance(outcome, asyncio.CancelledError),
        left,
        [book.title for book in await books.alist()],
    )


async def in_two_tasks_of_a_block(env: Any) -> list[str]:
    env.default.queue(TWO, TWO)
    async with async_atomic():
        outcomes = await asyncio.gather(_two().alist(), _two().alist(), return_exceptions=True)
    return sorted(type(outcome).__name__ for outcome in outcomes)


async def of_a_filled_queryset(env: Any) -> tuple[bool, bool, int]:
    """``aq()`` of a ``RawQuerySet`` that has its rows: whether the same objects come back, whether changing the list
    leaves the rows alone, and the statements sent."""
    env.default.queue(TWO)
    filled = _two()
    first = await filled.alist()
    kept = list(first)
    first.clear()
    again = await aq(filled.queryset).alist()
    again.pop()
    return (
        again[0] is kept[0],
        len(await filled.alist()) == len(kept),
        len(env.default.statements),
    )


async def of_a_filled_queryset_with_a_lookup(env: Any) -> list[Any]:
    """The prefetched relation of rows that were loaded before their lookups ran."""
    env.default.queue(TWO, [])
    books = _two()
    rows = await books.alist()
    pending = books.queryset.prefetch_related("editions")
    pending._result_cache = rows
    return [list(book.editions.all()) for book in await aq(pending).alist()]


async def two_at_once(env: Any) -> tuple[bool, int]:
    """Whether two concurrent calls share their objects, and the statements they sent."""
    env.default.queue(TWO, TWO)
    books = _two()
    first, second = await asyncio.gather(books.alist(), books.alist())
    return all(a is b for a, b in zip(first, second, strict=True)), len(env.default.statements)


async def two_at_once_with_a_lookup(env: Any) -> list[list[int]]:
    """How many related objects each row has, read as each of two concurrent calls returns. Both have their rows
    before a lookup is answered, so each has to run it (`TimeoutError` when one does not)."""
    books = _two().prefetch_related("editions")
    env.default.queue(TWO, TWO, [], [])
    statements = env.default.hold_statements()

    async def read() -> list[int]:
        return [len(book.editions.all()) for book in await books.alist()]

    calls = asyncio.gather(read(), read())
    await statements.wait_entered(2)
    lookups = env.default.hold_statements()
    statements.release()
    await lookups.wait_entered(2)
    lookups.release()
    return list(await calls)


async def after_a_cancelled_prefetch(env: Any) -> tuple[bool, int, list[int]]:
    """Whether the call was cancelled while its lookup ran, how often the statement ran after another call, and the
    related objects of that call's rows."""
    books = _two().prefetch_related("editions")
    env.default.queue(TWO)
    await _failure(books.alist())  # the lookup has no answer: the rows are kept
    held = env.default.hold_statements()
    task = asyncio.ensure_future(books.alist())
    await held.wait_entered()
    task.cancel()
    (outcome,) = await asyncio.gather(task, return_exceptions=True)
    env.default.hold_statements().release()
    env.default.queue([])
    related = [len(book.editions.all()) for book in await books.alist()]
    ran = [one for one in env.default.statements if one.sql == books.raw_query]
    return isinstance(outcome, asyncio.CancelledError), len(ran), related


FROM_DB: dict[str, Any] = {
    "without-the-mode": LegacyFromDbBook,
    "none": LegacyNoneBook,
    "none-with-the-mode": CurrentNoneBook,
}


async def of_a_from_db_override(env: Any, name: str) -> list[str | None]:
    """The fetch modes of the rows; None for a row that is None."""
    env.default.queue(TWO)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # Django's, for a from_db() without the mode
        rows = await aq(FROM_DB[name]._default_manager).raw("SELECT id, title FROM t").alist()
    return [None if row is None else type(row._state.fetch_mode).__name__ for row in rows]


async def on_an_unknown_alias() -> str | None:
    return await _failure(_two().using("nowhere").alist())


def in_a_prefetch() -> Any:
    return Prefetch("books", queryset=raw_books())


async def _failure(call: Any) -> str | None:
    try:
        await call
    except Exception as exc:
        return type(exc).__name__
    return None


def raw_of_a_manager() -> Any:
    """What ``aobjects.raw()`` answers for a manager with a ``raw()`` of its own."""
    bound: Any = BlockedItem.aobjects
    return bound.raw("SELECT 1")

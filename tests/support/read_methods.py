"""``alast``, ``aearliest``, ``alatest``, ``acontains``, ``aaggregate``, ``ain_bulk``, ``aexplain`` and
``aiterator`` against the sync methods they port: the value, the error and the statements, on the
harness catalog."""

from __future__ import annotations

import contextlib
import itertools
import re
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any

from asgiref.sync import async_to_sync
from django.db.models import (
    FETCH_PEERS,  # ty: ignore[missing-module-member] - missing from django-types
    Avg,
    Count,
    F,
    Max,
    Min,
    Model,
    Prefetch,
    Q,
    Sum,
)

from asyncopation import afetch, aq, arefresh_from_db, async_atomic, observe
from harness.catalog.models import Author, AuthorProfile, Book, BookEdition, FieldZoo, Tag
from tests.support.own_reads import Recording, SynchronousManager, WithVersions
from tests.support.prefetch_trio import _async_statements, _sync_statements, in_sync
from tests.support.snapshot import snapshot_row

type Call = tuple[Callable[[], Any], str, tuple[Any, ...], dict[str, Any]]


def _call(build: Callable[[], Any], method: str, *args: Any, **kwargs: Any) -> Call:
    """``build().<method>(*args, **kwargs)``, awaited on our side as ``a<method>``."""
    return build, method, args, kwargs


def books() -> Any:
    return Book.objects.order_by("pk")


def _author(index: int) -> Callable[[], Any]:
    """An argument that is read from the database: the author at ``index``."""
    return lambda: Author.objects.order_by("pk")[index]


def _book(index: int) -> Callable[[], Any]:
    return lambda: books()[index]


def _pks(*indexes: int, of: Any = Book) -> Callable[[], Any]:
    """An argument that is read from the database: the pks at ``indexes`` (the seed's pks change)."""
    return lambda: [of.objects.order_by("pk").values_list("pk", flat=True)[i] for i in indexes]


CALLS: dict[str, Call] = {
    "last": _call(books, "last"),
    "last-by-the-meta-ordering": _call(Book.objects.all, "last"),
    "last-unordered": _call(lambda: Book.objects.order_by(), "last"),
    "last-by-two-fields": _call(lambda: Book.objects.order_by("author", "-pages", "pk"), "last"),
    "last-nulls-last": _call(
        lambda: Book.objects.order_by(F("published_at").asc(nulls_last=True), "pk"), "last"
    ),
    "last-of-none": _call(lambda: books().filter(pk=-1), "last"),
    "last-of-values": _call(lambda: books().values("title"), "last"),
    "last-of-a-slice": _call(lambda: books()[:3], "last"),
    "last-of-a-composite-key": _call(lambda: BookEdition.objects.all(), "last"),
    "last-with-a-relation": _call(lambda: books().select_related("author"), "last"),
    "last-with-a-prefetch": _call(lambda: books().prefetch_related("tags"), "last"),
    "last-of-an-unordered-aggregation": _call(
        lambda: Book.objects.order_by().values("author").annotate(n=Count("pk")), "last"
    ),
    "earliest": _call(books, "earliest", "published_at", "pk"),
    "earliest-descending": _call(books, "earliest", "-pages", "pk"),
    "earliest-without-a-field": _call(books, "earliest"),
    "earliest-of-none": _call(lambda: books().filter(pk=-1), "earliest", "pk"),
    "earliest-of-a-slice": _call(lambda: books()[:3], "earliest", "pk"),
    "latest": _call(books, "latest", "pages", "pk"),
    "latest-through-a-relation": _call(books, "latest", "author__name", "pk"),
    "latest-without-a-field": _call(books, "latest"),
    "latest-of-none": _call(lambda: books().none(), "latest", "pk"),
    "latest-of-a-slice": _call(lambda: books()[:3], "latest", "pk"),
    "contains": _call(lambda: Author.objects.all(), "contains", _author(0)),
    "contains-not": _call(lambda: Author.objects.filter(pk=-1), "contains", _author(0)),
    "contains-in-a-slice": _call(
        lambda: Author.objects.order_by("pk")[1:3], "contains", _author(0)
    ),
    "contains-another-model": _call(books, "contains", _author(0)),
    "contains-an-unsaved-object": _call(books, "contains", Book()),
    "contains-no-object": _call(books, "contains", 1),
    "contains-after-values": _call(lambda: Author.objects.values(), "contains", _author(0)),
    "contains-in-a-union": _call(
        lambda: (
            Author.objects.filter(pk=1).order_by().union(Author.objects.filter(pk=2).order_by())
        ),
        "contains",
        _author(0),
    ),
    "aggregate": _call(books, "aggregate", Avg("price"), Max("published_at"), pages=Sum("pages")),
    "aggregate-of-an-expression": _call(
        books, "aggregate", ratio=Sum(F("pages") * 2), n=Count("pk", filter=Q(published=True))
    ),
    "aggregate-of-another-aggregate": _call(
        books, "aggregate", low=Min("pages"), twice=F("low") + F("low")
    ),
    "aggregate-of-a-slice": _call(lambda: books()[2:9], "aggregate", Sum("pages")),
    "aggregate-of-annotations": _call(
        lambda: Author.objects.annotate(n=Count("books")), "aggregate", Max("n"), Avg("n")
    ),
    "aggregate-of-none": _call(
        lambda: books().none(),
        "aggregate",
        Sum("pages"),
        n=Count("pk"),
        low=Min("pages", default=7),
    ),
    "aggregate-of-nothing": _call(books, "aggregate"),
    "aggregate-of-a-distinct": _call(
        lambda: Book.objects.order_by().values("author").distinct(), "aggregate", Count("author")
    ),
    "aggregate-of-a-converted-field": _call(FieldZoo.objects.all, "aggregate", Max("decimal")),
    "aggregate-without-an-alias": _call(books, "aggregate", Sum(F("pages") + 1)),
    "aggregate-of-no-expression": _call(books, "aggregate", "pages"),
    "aggregate-of-no-aggregate": _call(books, "aggregate", n=F("pages")),
    "aggregate-of-an-unknown-field": _call(books, "aggregate", Sum("nothing")),
    "in-bulk": _call(books, "in_bulk", _pks(2, 0, 1)),
    "in-bulk-of-missing-rows": _call(books, "in_bulk", lambda: [*_pks(1)(), -1]),
    "in-bulk-of-an-iterator": _call(books, "in_bulk", lambda: iter(_pks(0, 1, 2, 3)())),
    "in-bulk-of-nothing": _call(books, "in_bulk", []),
    "in-bulk-of-nothing-by-any-field": _call(books, "in_bulk", [], field_name="title"),
    "in-bulk-of-everything": _call(Author.objects.all, "in_bulk"),
    "in-bulk-by-a-unique-field": _call(
        Author.objects.all, "in_bulk", ["author-1@example.com"], field_name="email"
    ),
    "in-bulk-by-any-field": _call(books, "in_bulk", ["x"], field_name="title"),
    "in-bulk-by-an-unknown-field": _call(books, "in_bulk", ["x"], field_name="nothing"),
    "in-bulk-of-a-slice": _call(lambda: books()[:3], "in_bulk", [1]),
    "in-bulk-of-values": _call(lambda: books().values("title"), "in_bulk", _pks(0, 1)),
    "in-bulk-of-values-with-the-key": _call(
        lambda: books().values("pk", "title"), "in_bulk", _pks(0)
    ),
    "in-bulk-of-whole-value-rows": _call(
        lambda: (
            books().annotate(double=F("pages") * 2).extra(select={"p": "pages"}).values().order_by()
        ),
        "in_bulk",
        _pks(0, 1),
    ),
    "in-bulk-of-values-list": _call(
        lambda: books().values_list("title", "pages"), "in_bulk", _pks(0)
    ),
    "in-bulk-of-values-list-with-the-key": _call(
        lambda: books().values_list("title", "pk"), "in_bulk", _pks(0, 1)
    ),
    "in-bulk-of-named-rows": _call(
        lambda: books().values_list("title", named=True), "in_bulk", _pks(0, 1)
    ),
    "in-bulk-of-flat-rows": _call(
        lambda: books().values_list("title", flat=True), "in_bulk", _pks(0, 1)
    ),
    "in-bulk-of-flat-keys": _call(
        lambda: books().values_list("pk", flat=True), "in_bulk", _pks(0, 1)
    ),
    "in-bulk-of-a-composite-key": _call(
        BookEdition.objects.all, "in_bulk", _pks(0, 3, of=BookEdition)
    ),
    "in-bulk-with-a-prefetch": _call(
        lambda: books().prefetch_related("author"), "in_bulk", _pks(0, 1, 2)
    ),
}
# The class overrides every read method, and its declared versions do the same (#147).
_OWN = {
    "first": [],
    "last": [],
    "earliest": ["pk"],
    "latest": ["pk"],
    "count": [],
    "exists": [],
    "contains": [_book(0)],
    "aggregate": [Count("pk")],
    "in_bulk": [_pks(0, 1)],
}
CALLS |= {
    f"own-{name}": _call(lambda: WithVersions(Book), name, *given) for name, given in _OWN.items()
}
CALLS["own-get"] = _call(lambda: WithVersions(Book).filter(title="book-0"), "get")
CALLS["own-get-or-create"] = _call(lambda: WithVersions(Tag), "get_or_create", name="tag-1")
CALL_NAMES = list(CALLS)
WITHOUT_ROWS = {
    "in-bulk-by-any-field",
    "in-bulk-by-an-unknown-field",
    "in-bulk-of-a-slice",
    "in-bulk-of-nothing",
    "in-bulk-of-nothing-by-any-field",
}
"""The ``in_bulk`` cases that answer no row (an error, or an empty list of ids)."""
IN_BULK_NAMES = sorted({name for name in CALLS if name.startswith("in-bulk")} - WITHOUT_ROWS)


@dataclass(frozen=True)
class Outcome:
    value: Any
    error: tuple[str, str] | None
    statements: list[tuple[str, tuple[Any, ...]]]


@dataclass(frozen=True)
class Compared:
    django: Outcome
    ours: Outcome


def described(value: Any) -> Any:
    """``value`` with the types that ``==`` hides: instances as snapshots, dicts in order."""
    if isinstance(value, Model):
        return snapshot_row(value)
    if isinstance(value, dict):
        return [(described(key), described(item)) for key, item in value.items()]
    if isinstance(value, list):
        return [described(item) for item in value]
    if isinstance(value, tuple):  # what an override of `own_reads` answers
        return "tuple", [described(item) for item in value]
    return type(value).__name__, value


def _error(exc: Exception) -> tuple[str, str]:
    return type(exc).__name__, str(exc)


async def compared(name: str) -> Compared:
    """One call on both sides."""
    build, method, given, kwargs = CALLS[name]

    def arguments() -> list[Any]:  # for one side: an iterator is read once
        return [arg() if callable(arg) else arg for arg in given]

    django_args, args = await in_sync(lambda: (arguments(), arguments()))

    def django() -> Outcome:
        with _sync_statements() as log:
            try:
                value = getattr(build(), method)(*django_args, **kwargs)
            except Exception as exc:
                return Outcome(None, _error(exc), log)
        return Outcome(described(value), None, log)

    expected = await in_sync(django)
    with _async_statements() as log:
        try:
            value = await getattr(aq(build()), f"a{method}")(*args, **kwargs)
        except Exception as exc:
            return Compared(expected, Outcome(None, _error(exc), log))
    return Compared(expected, Outcome(described(value), None, log))


KEY_DEFERRED: dict[str, Callable[[], Any]] = {
    "defer": lambda: Author.objects.defer("email", "name"),
    "only": lambda: Author.objects.only("name"),
    "loaded-by-only": lambda: Author.objects.only("email"),
    "loaded-by-defer": lambda: Author.objects.defer("name"),
}


async def in_bulk_by_a_deferred_key(name: str) -> tuple[Any, Any, int, int]:
    """``in_bulk(field_name="email")`` of a QuerySet that may defer it: (Django's answer, ours, its
    statements, ours). The snapshots tell which fields are loaded."""
    emails = ["author-1@example.com", "author-2@example.com"]

    def django() -> tuple[Any, int]:
        with _sync_statements() as log:
            found = KEY_DEFERRED[name]().in_bulk(emails, field_name="email")
        return described(found), len(log)

    expected, count = await in_sync(django)
    with _async_statements() as log:
        found = await aq(KEY_DEFERRED[name]()).ain_bulk(emails, field_name="email")
    return expected, described(found), count, len(log)


async def in_bulk_by_a_relation(*selected: str) -> tuple[list[int], int, Any, int]:
    """``in_bulk(field_name="author")`` of profiles, whose key is the related object: (the pks of
    Django's keys, its statements, the pks of our keys or our error, our statements)."""

    def django() -> tuple[list[int], list[int], int]:
        ids = list(AuthorProfile.objects.order_by("pk").values_list("author", flat=True)[:2])
        with _sync_statements() as log:
            found = AuthorProfile.objects.in_bulk(ids, field_name="author")
            keys = sorted(author.pk for author in found)
        return ids, keys, len(log)

    ids, keys, count = await in_sync(django)
    profiles = (
        AuthorProfile.objects.select_related(*selected) if selected else AuthorProfile.objects
    )
    with _async_statements() as log:
        try:
            found = await aq(profiles).ain_bulk(ids, field_name="author")
        except Exception as exc:
            return keys, count, type(exc).__name__, len(log)
    return keys, count, sorted(author.pk for author in found), len(log)


async def filled_cache_answers() -> tuple[bool, bool, int]:
    """``acontains()`` of an evaluated QuerySet: (an author it has, one it has not, statements)."""
    first, last = await in_sync(lambda: [_author(0)(), _author(4)()])
    queryset = aq(Author.objects.order_by("pk")[:2])
    await queryset.alist()
    with _async_statements() as log:
        return await queryset.acontains(first), await queryset.acontains(last), len(log)


# -- explain ----------------------------------------------------------------------------------


async def explained(options: dict[str, Any]) -> tuple[Outcome, Outcome]:
    """``explain(**options)`` of one query on both sides, without the plan's numbers (costs, times)."""

    def django() -> Outcome:
        with _sync_statements() as log:
            try:
                plan = books().filter(pages__gt=1).explain(**options)
            except Exception as exc:
                return Outcome(None, _error(exc), log)
        return Outcome(_plan_shape(plan), None, log)

    expected = await in_sync(django)
    with _async_statements() as log:
        try:
            plan = await aq(books().filter(pages__gt=1)).aexplain(**options)
        except Exception as exc:
            return expected, Outcome(None, _error(exc), log)
    return expected, Outcome(_plan_shape(plan), None, log)


def _plan_shape(plan: Any) -> tuple[str, str]:
    return type(plan).__name__, re.sub(r"\d+(\.\d+)?(e-?\d+)?", "N", plan)


# -- aiterator --------------------------------------------------------------------------------

ITERATIONS: dict[str, Callable[[], Any]] = {
    "instances": books,
    "a-relation": lambda: books().select_related("author"),
    "values": lambda: books().values("title", "pages"),
    "values-list": lambda: books().values_list("title", "pages"),
    "named": lambda: books().values_list("title", named=True),
    "flat": lambda: books().values_list("title", flat=True),
    "annotated": lambda: Author.objects.annotate(n=Count("books")).order_by("pk"),
    "converted-fields": lambda: FieldZoo.objects.order_by("pk"),
    "an-extra-ordering-column": lambda: (
        Book.objects.extra(select={"p": "pages"}).order_by("p", "pk").values_list("title")
    ),
    "a-distinct-ordered-by-an-unselected-column": lambda: (
        Book.objects.order_by("pages", "pk").values_list("title").distinct()
    ),
    "union": lambda: (
        Tag.objects.filter(name__lt="tag-2")
        .order_by()
        .union(Tag.objects.filter(name__gt="tag-3").order_by())
    ).order_by("pk"),
    "slice": lambda: books()[2:9],
    "none": lambda: books().none(),
    "composite-key": lambda: BookEdition.objects.all(),
    "prefetch": lambda: books().prefetch_related("author", "tags"),
    "nested-prefetch": lambda: Author.objects.order_by("pk").prefetch_related(
        Prefetch("books", Book.objects.order_by("-pk"), to_attr="shelf"), "books__tags"
    ),
    "prefetch-of-values": lambda: books().prefetch_related("tags").values("pk"),
}
ITERATION_NAMES = list(ITERATIONS)
ITERATIONS_WITH_ROWS = sorted(set(ITERATIONS) - {"none"})


@contextlib.contextmanager
def _started_statements() -> Generator[list[tuple[str, tuple[Any, ...]]]]:
    """The statements in the order they started: a stream finishes after the queries made while it
    was open."""
    log: list[tuple[str, tuple[Any, ...]]] = []

    def record(event: Any) -> None:
        if event.name == "query_started":
            log.append((event.sql, tuple(event.params or ())))

    with observe(record, params=True):
        yield log


async def iterated(name: str, chunk_size: int, *, in_block: bool) -> Compared:
    """``iterator(chunk_size)`` and ``aiterator(chunk_size)``: the rows, the stream's statement, then
    the prefetches of each chunk."""
    build = ITERATIONS[name]

    def django() -> Outcome:
        with _sync_statements() as log:
            rows = list(build().iterator(chunk_size))
        return Outcome([described(row) for row in rows], None, log)

    expected = await in_sync(django)
    block = async_atomic() if in_block else contextlib.nullcontext()
    async with block:
        with _started_statements() as log:
            rows = [row async for row in aq(build()).aiterator(chunk_size)]
    return Compared(expected, Outcome([described(row) for row in rows], None, log))


@dataclass(frozen=True)
class Closed:
    titles: list[str]
    count_after: int
    in_flight: int
    cache_filled: bool


async def left_early(*, in_block: bool) -> Closed:
    """Two rows of an ``aiterator()`` closed with ``aclosing``, then another query on the same
    connection owner."""
    from asyncopation.connection import registry

    queryset = aq(books())
    block = async_atomic() if in_block else contextlib.nullcontext()
    titles: list[str] = []
    async with block:
        async with contextlib.aclosing(queryset.aiterator(chunk_size=2)) as rows:
            async for book in rows:
                titles.append(book.title)
                if len(titles) == 3:
                    break
        count = await aq(Book.objects.all()).acount()
    return Closed(
        titles, count, registry.in_flight("default"), queryset.queryset._result_cache is not None
    )


async def book_counts() -> tuple[list[str], int]:
    titles = await in_sync(lambda: list(books().values_list("title", flat=True)))
    return titles, len(titles)


async def fetched_while_iterating(chunk_size: int) -> Compared:
    """The author of every book, read while iterating: ``afetch()`` in an ``aiterator()`` loop, and
    Django's attribute access under ``FETCH_PEERS`` over ``iterator()`` read in lists of
    ``chunk_size``, as Django's own ``aiterator()`` reads it."""

    def django() -> Outcome:
        with _sync_statements() as log:
            rows = books().fetch_mode(FETCH_PEERS).iterator(chunk_size)
            names = [
                (book.pk, book.author.name)
                for chunk in itertools.batched(rows, chunk_size)
                for book in chunk
            ]
        return Outcome(names, None, log)

    expected = await in_sync(django)
    names = []
    with _started_statements() as log:
        async with contextlib.aclosing(aq(books()).aiterator(chunk_size)) as rows:
            async for book in rows:
                names.append((book.pk, (await afetch(book, "author")).name))
    return Compared(expected, Outcome(names, None, log))


async def read_on_after_the_block(*lookups: str) -> tuple[int, str, str]:
    """An ``aiterator()`` started in a block: (rows read, the error of a query in its loop, the
    error of reading on once the block has ended)."""
    count = 0
    async with contextlib.aclosing(
        aq(books().prefetch_related(*lookups)).aiterator(chunk_size=2)
    ) as rows:
        async with async_atomic():
            await anext(rows)
            in_the_loop = await _name_of_the_error(aq(Book.objects.all()).acount())
        count += 1
        await anext(rows)  # the rest of the chunk was loaded in the block
        count += 1
        return count, in_the_loop, await _name_of_the_error(anext(rows))


async def _name_of_the_error(awaitable: Any) -> str:
    try:
        await awaitable
    except Exception as exc:
        return type(exc).__name__
    return "none"


async def counts_of_a_manager_with_its_own_count() -> tuple[int, int, int]:
    """Django's ``manager.acount()``, ours, and the number of books."""
    manager: Any = SynchronousManager()
    manager.model = Book

    async def acount() -> int:
        return await manager.acount()

    django = await in_sync(lambda: async_to_sync(acount)())
    return django, await aq(manager).acount(), await aq(Book.objects.all()).acount()


async def refreshed_through_a_version() -> tuple[str, str]:
    """The title of a book, and what ``arefresh_from_db()`` with a QuerySet class that has its own ``aget()``
    writes over a changed one."""
    book = await aq(books()).afirst()
    title, book.title = book.title, "changed"
    await arefresh_from_db(book, from_queryset=Recording(Book))
    return title, book.title

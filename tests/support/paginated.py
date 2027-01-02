"""Django's ``AsyncPaginator`` over Asyncopation's QuerySets beside ``Paginator`` over Django's: everything that a
page and its paginator answer, and how many queries each side runs."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from django.core.paginator import (
    AsyncPaginator,  # ty: ignore[missing-module-member] - missing from django-types
    InvalidPage,
    Paginator,
)
from django.template import Context, Engine
from django.test import RequestFactory

from asyncopation import aq
from harness.catalog.models import Book
from tests.support.capture.counts import Counts, counted_async, counted_sync, thread_counted
from tests.support.seeded import in_sync
from tests.support.snapshot import snapshot_result


@dataclass(frozen=True)
class Case:
    """``page(number)`` (or ``get_page(number)``) of a paginator of ``build()``. ``number`` may be negative: counted
    from the end, as an index, because the number of rows is the seed's."""

    build: Callable[[], Any]
    number: Any
    per_page: int = 4
    method: str = "page"
    options: dict[str, Any] = field(default_factory=dict)


def _books() -> Any:
    return Book.objects.order_by("pk")


def _eleven() -> Any:
    """In pages of four, the last one has three rows: with ``orphans=3`` they join the page before."""
    return _books()[:11]


def _none() -> Any:
    return Book.objects.filter(pk=-1).order_by("pk")


_BUILDS: dict[str, Callable[[], Any]] = {
    "instances": _books,
    "a-relation": lambda: _books().select_related("author"),
    "a-prefetch": lambda: _books().prefetch_related("tags"),
    "values": lambda: _books().values("title", "pages"),
    "flat-values": lambda: _books().values_list("title", flat=True),
}
CASES: dict[str, Case] = {
    **{f"first-page-of-{name}": Case(build, 1) for name, build in _BUILDS.items()},
    "middle-page": Case(_books, 2),
    "last-page": Case(_books, -1),
    "one-page": Case(_books, 1, per_page=10_000),
    "orphans-join-the-last-page": Case(_eleven, 2, options={"orphans": 3}),
    "orphans-before-the-last-page": Case(_eleven, 1, options={"orphans": 3}),
    "orphans-leave-no-third-page": Case(_eleven, 3, options={"orphans": 3}),
    "too-many-rows-for-orphans": Case(_eleven, 3, options={"orphans": 2}),
    "no-rows": Case(_none, 1),
    "no-rows-not-allowed": Case(_none, 1, options={"allow_empty_first_page": False}),
    "no-rows-second-page": Case(_none, 2),
    "past-the-end": Case(_books, 10_000),
    "zero": Case(_books, 0),
    "not-a-number": Case(_books, "x"),
    "a-number-as-text": Case(_books, "2"),
    "get-past-the-end": Case(_books, 10_000, method="get_page"),
    "get-not-a-number": Case(_books, "x", method="get_page"),
    "get-without-a-number": Case(_books, None, method="get_page"),
    "get-of-no-rows": Case(_none, 5, method="get_page"),
}


@dataclass(frozen=True)
class Answers:
    rows: Any
    facts: dict[str, Any]


@dataclass(frozen=True)
class Compared:
    django: Answers | tuple[str, str]
    ours: Answers | tuple[str, str]
    django_queries: Counts
    our_queries: Counts

    @property
    def our_length(self) -> int:
        """The rows on our page; fails when there was none."""
        assert isinstance(self.ours, Answers)
        return self.ours.facts["length"]


def _failed(exc: Exception) -> tuple[str, str]:
    return type(exc).__name__, str(exc)


def _or_error(call: Callable[[], Any]) -> Any:
    try:
        return call()
    except InvalidPage as exc:
        return _failed(exc)


async def _or_error_async(call: Callable[[], Awaitable[Any]]) -> Any:
    try:
        return await call()
    except InvalidPage as exc:
        return _failed(exc)


def _django(case: Case, number: Any) -> Answers | tuple[str, str]:
    paginator: Any = Paginator(case.build(), case.per_page, **case.options)
    try:
        page = getattr(paginator, case.method)(number)
    except InvalidPage as exc:
        return _failed(exc)
    rows = list(page)
    return Answers(
        snapshot_result(rows),
        {
            "length": len(page),
            "number": page.number,
            "count": paginator.count,
            "num_pages": paginator.num_pages,
            "page_range": list(paginator.page_range),
            "elided": list(paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)),
            "has_next": page.has_next(),
            "has_previous": page.has_previous(),
            "has_other_pages": page.has_other_pages(),
            "next_page_number": _or_error(page.next_page_number),
            "previous_page_number": _or_error(page.previous_page_number),
            "start_index": page.start_index(),
            "end_index": page.end_index(),
        },
    )


async def _ours(case: Case, number: Any, read: str) -> Answers | tuple[str, str]:
    paginator = AsyncPaginator(aq(case.build()), case.per_page, **case.options)
    try:
        page = await getattr(paginator, f"a{case.method}")(number)
    except InvalidPage as exc:
        return _failed(exc)
    rows = [row async for row in page] if read == "loop" else await page.aget_object_list()
    # Also fills the page for len(), without a query after the loop.
    assert snapshot_result(await page.aget_object_list()) == snapshot_result(rows)
    elided = paginator.aget_elided_page_range(page.number, on_each_side=1, on_ends=1)
    return Answers(
        snapshot_result(rows),
        {
            "length": len(page),
            "number": page.number,
            "count": await paginator.acount(),
            "num_pages": await paginator.anum_pages(),
            "page_range": list(await paginator.apage_range()),
            "elided": [one async for one in elided],
            "has_next": await page.ahas_next(),
            "has_previous": await page.ahas_previous(),
            "has_other_pages": await page.ahas_other_pages(),
            "next_page_number": await _or_error_async(page.anext_page_number),
            "previous_page_number": await _or_error_async(page.aprevious_page_number),
            "start_index": await page.astart_index(),
            "end_index": await page.aend_index(),
        },
    )


async def compared(case: Case, read: str = "loop") -> Compared:
    """``read``: our rows come from ``async for`` over the page (``loop``) or from ``aget_object_list()`` (``list``)."""
    number = case.number
    if isinstance(number, int) and number < 0:
        paginator = Paginator(case.build(), case.per_page, **case.options)
        number += 1 + await in_sync(lambda: paginator.num_pages)
    django, django_queries = await in_sync(lambda: counted_sync(lambda: _django(case, number)))
    ours, our_queries = await counted_async(lambda: _ours(case, number, read))
    return Compared(django, ours, django_queries, our_queries)


async def every_page(per_page: int) -> tuple[list[Any], list[Any]]:
    """The titles of each page, from Django's loop over a ``Paginator`` and from ``async for`` over ours."""

    def django() -> list[Any]:
        pages: Any = Paginator(_books(), per_page)
        return [[book.title for book in page] for page in pages]

    paginator = AsyncPaginator(Book.aobjects.order_by("pk"), per_page)
    return await in_sync(django), [[book.title async for book in page] async for page in paginator]


def _view_of_the_guide(language: str) -> Any:
    """``book_list`` as ``docs/guide/reading<language>.md`` has it."""
    guide = Path(__file__).parents[2] / "docs" / "guide" / f"reading{language}.md"
    (code,) = re.findall(r"```python\n([^`]*AsyncPaginator[^`]*)```", guide.read_text("utf-8"))
    names: dict[str, Any] = {"Book": Book}
    exec(code, names)
    return names["book_list"]


async def viewed(given: dict[str, str], language: str = "") -> tuple[Any, Any, Counts]:
    """The view of the guide for the query string ``given``: (what Django's paginator has there, the answer, queries)."""

    def django() -> Any:
        paginator = Paginator(Book.objects.order_by("title", "pk"), 25)
        page: Any = paginator.get_page(given.get("page"))
        titles = [book.title for book in page]
        return {"books": titles, "page": page.number, "pages": paginator.num_pages}

    view = _view_of_the_guide(language)
    response, queries = await counted_async(lambda: view(RequestFactory().get("/", given)))
    return await in_sync(django), json.loads(response.content), queries


async def in_a_template() -> tuple[str, str]:
    """A page that was read, in a template: (the titles of its rows, what a loop over the page shows, followed by
    ``page.has_next``)."""
    page = await AsyncPaginator(Book.aobjects.order_by("pk"), per_page=3).aget_page(1)
    books = await page.aget_object_list()
    source = "{% for book in page %}[{{ book.title }}]{% endfor %}{{ page.has_next }}"
    shown = Engine().from_string(source).render(Context({"page": page}))
    return "".join(f"[{book.title}]" for book in books), shown


async def queries_of_django_s_queryset() -> tuple[Counts, Counts]:
    """A page of ``AsyncPaginator`` over a QuerySet of ``Book.objects``: (queries of Asyncopation, queries of
    Django's connection in its thread)."""

    async def read() -> None:
        page = await AsyncPaginator(_books(), 4).aget_page(1)
        await page.aget_object_list()

    async with thread_counted() as in_thread:
        _, ours = await counted_async(read)
    return ours, in_thread.counts

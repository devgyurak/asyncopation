"""The query counts of the site's N+1 page (`books-with-authors`, issue #16), read by calling the
views in process: Django's `CaptureQueriesContext` for the sync one, `capture_queries` for ours."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from django.test import RequestFactory

from harness.catalog.models import Book
from harness.site import views
from tests.support.capture.counts import AsyncCounter, Counts, SyncCounter
from tests.support.seeded import in_sync


def _request() -> Any:
    return RequestFactory().get("/")


def _sync_page() -> Counts:
    with SyncCounter() as counter:
        views.sync_books_with_authors(_request())
    return counter.counts


async def sync_page_queries() -> Counts:
    """`/sync/books-with-authors/`: `prefetch_related("author")`."""
    return await in_sync(_sync_page)


async def _counted(page: Callable[[], Awaitable[Any]]) -> Counts:
    with AsyncCounter() as counter:
        await page()
    return counter.counts


async def aopt_page_queries() -> Counts:
    """`/aopt/books-with-authors/`: one `afetch("author")` for every peer."""
    return await _counted(lambda: views.aopt_books_with_authors(_request()))


async def one_by_one_queries() -> Counts:
    """The same page with one `AFETCH_ONE` load per book: the N+1."""
    from asyncopation import AFETCH_ONE

    async def page() -> None:
        for book in await Book.aobjects.all()[: views.PAGE].alist():
            await book.afetch("author", mode=AFETCH_ONE)

    return await _counted(page)

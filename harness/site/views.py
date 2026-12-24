"""Benchmark / e2e endpoints, one variant per execution model.

Each scenario is implemented three times (docs/design/plan.md §5.2):
    /sync/...  WSGI + sync ORM              (served by gunicorn)
    /core/...  ASGI + Django core async ORM (sync_to_async wrappers)
    /aopt/...  ASGI + Asyncopation          (works from Phase 1; until then 500 -> e2e xfail)

Scenarios (every variant runs the same number of queries, tests/integration/test_site_queries.py)
    book/<pk>/          single-row lookup
    dashboard/          three independent queries (async variants use asyncio.gather)
    books-with-authors/ N+1 candidate (sync/core: prefetch_related, aopt: afetch peers)
    orders/ (POST)      a view decorated with @atomic / @async_atomic writes in a savepoint of
                        one module-level atomic() / async_atomic() instance shared by concurrent
                        requests (aopt: `harness.site.aopt_orders`); its commit hook sets the
                        `X-Order-Hooked: true` response header once the transaction committed
    orders/with-django/ (POST, aopt only) Django's own `asave()` in a block, refused (ADR-0016)
    authors/<pk>/delete/ (POST) a delete with its cascade (`harness.site.deletes`)
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from functools import partial
from typing import Any

from django.db import transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from asyncopation import async_atomic
from harness.catalog.models import Author, Book, Order, Tag

HOOKED_HEADER = "X-Order-Hooked"
"""Set to ``true`` by the commit hook of the ``orders`` scenario (every variant)."""

PAGE = 20


def _book(b: Book) -> dict[str, Any]:
    return {"id": b.pk, "title": b.title, "price": str(b.price)}


# ------------------------------------------------------------------ health (harness self-check)
async def health(request: HttpRequest) -> JsonResponse:
    return JsonResponse({"db": "ok", "books": await Book.objects.acount()})


async def ready(request: HttpRequest) -> JsonResponse:
    """The process answers. No query: `health` would open Django's pool in the Asyncopation server too,
    and the benchmark counts the connections."""
    return JsonResponse({"ready": True})


async def diag_pool(request: HttpRequest) -> JsonResponse:
    """Registry state of this server process (e2e lifecycle tests, ADR-0004 validation)."""
    from asyncopation.connection import registry

    aliases = sorted({alias for alias, _ in registry.entries()})
    return JsonResponse(
        {
            "entries": aliases,
            "server_info": all(registry.server_info(a) is not None for a in aliases),
            "pool": {a: dataclasses.asdict(registry.pool_stats(a)) for a in aliases},
        }
    )


# ------------------------------------------------------------------ sync
def sync_book(request: HttpRequest, pk: int) -> JsonResponse:
    return JsonResponse(_book(Book.objects.get(pk=pk)))


def sync_dashboard(request: HttpRequest) -> JsonResponse:
    author = Author.objects.order_by("pk")[:1].get()
    return JsonResponse(
        {
            "author": author.name,
            "books": Book.objects.count(),
            "tag": Tag.objects.order_by("pk")[0].name,
        }
    )


def sync_books_with_authors(request: HttpRequest) -> JsonResponse:
    books = Book.objects.prefetch_related("author")[:PAGE]
    return JsonResponse({"items": [_book(b) | {"author": b.author.name} for b in books]})


SYNC_ORDER_BLOCK = transaction.atomic()
"""One module-level instance shared by every request (Django's documented reuse of ``atomic()``),
the sync twin of ``aopt_orders.ORDER_BLOCK``."""


def mark_hooked(response: HttpResponse) -> None:
    """The commit hook of every ``orders`` variant: it runs after the COMMIT, before the response
    leaves the view's decorator."""
    response[HOOKED_HEADER] = "true"


def _create_order(payload: dict[str, Any]) -> HttpResponse:
    with SYNC_ORDER_BLOCK:
        order = Order.objects.create(book_id=payload["book"], quantity=payload["quantity"])
    response = JsonResponse({"id": order.pk}, status=201)
    transaction.on_commit(partial(mark_hooked, response))
    return response


@csrf_exempt
@transaction.atomic
def sync_create_order(request: HttpRequest) -> HttpResponse:
    return _create_order(json.loads(request.body))


# ------------------------------------------------------------------ Django core async (sync_to_async)
async def core_book(request: HttpRequest, pk: int) -> JsonResponse:
    return JsonResponse(_book(await Book.objects.aget(pk=pk)))


async def core_dashboard(request: HttpRequest) -> JsonResponse:
    author, count, tag = await asyncio.gather(
        Author.objects.order_by("pk")[:1].aget(),
        Book.objects.acount(),
        Tag.objects.order_by("pk")[:1].aget(),
    )
    return JsonResponse({"author": author.name, "books": count, "tag": tag.name})


async def core_books_with_authors(request: HttpRequest) -> JsonResponse:
    books = [b async for b in Book.objects.prefetch_related("author")[:PAGE]]
    return JsonResponse({"items": [_book(b) | {"author": b.author.name} for b in books]})


@csrf_exempt
async def core_create_order(request: HttpRequest) -> HttpResponse:
    # Core has no async atomic(); a transaction forces you back into a sync function.
    from asgiref.sync import sync_to_async

    payload = json.loads(request.body)
    return await sync_to_async(transaction.atomic(_create_order))(payload)


# ------------------------------------------------------------------ Asyncopation
# The Asyncopation variant of each scenario, through the `aobjects` descriptor of the catalog models.
async def aopt_book(request: HttpRequest, pk: int) -> JsonResponse:
    return JsonResponse(_book(await Book.aobjects.aget(pk=pk)))


async def aopt_dashboard(request: HttpRequest) -> JsonResponse:
    author, count, tag = await asyncio.gather(
        Author.aobjects.order_by("pk").afirst(),
        Book.aobjects.acount(),
        Tag.aobjects.afirst(),
    )
    return JsonResponse({"author": author.name, "books": count, "tag": tag.name})


async def aopt_books_with_authors(request: HttpRequest) -> JsonResponse:
    books = await Book.aobjects.all()[:PAGE].alist()
    await books[0].afetch("author")  # AFETCH_PEERS: one query loads every peer's author
    return JsonResponse({"items": [_book(b) | {"author": b.author.name} for b in books]})


@csrf_exempt
@async_atomic
async def aopt_create_order(request: HttpRequest) -> HttpResponse:
    from harness.site.aopt_orders import create_order

    return await create_order(json.loads(request.body))


@csrf_exempt
async def aopt_save_with_django(request: HttpRequest) -> HttpResponse:
    from harness.site.aopt_orders import save_with_django

    return await save_with_django(json.loads(request.body))

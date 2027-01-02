"""Routes of the django-bolt server that the example does not have: `/diag` (Django's connections so far and the
pools, one per worker loop), and other uses of its pagination adapter."""

from __future__ import annotations

from typing import Any

from django.db.backends.signals import connection_created
from django_bolt import BoltAPI
from django_bolt.pagination import paginate
from django_bolt.serializers import Serializer
from library.bolt_adapter import NativePagination
from library.bolt_api import BookRow
from library.models import Book

from asyncopation import aq, async_atomic
from asyncopation.connection import registry

api = BoltAPI()
counts = {"django_connections": 0}
SHARED = Book.aobjects.select_related("author").order_by("-id")[:200]


def _connected(**kwargs: Any) -> None:
    counts["django_connections"] += 1


connection_created.connect(_connected)


@api.get("/diag")
async def diag() -> dict[str, int]:
    return {**counts, "pools": len(registry._entries)}


class InATransaction(NativePagination):
    async def paginate_queryset(self, queryset: Any, request: Any, **params: Any) -> Any:
        async with async_atomic():
            return await super().paginate_queryset(queryset, request, **params)


@api.get("/more/django")
@paginate(InATransaction)
async def of_django() -> list[BookRow]:
    return Book.objects.select_related("author").order_by("-id")  # ty: ignore[invalid-explicit-return] - bolt serializes the QuerySet rows


@api.get("/more/aq")
@paginate(InATransaction)
async def of_aq() -> list[BookRow]:
    books: Any = aq(Book.objects.select_related("author").order_by("-id"))
    return books


@api.get("/more/shared")
@paginate(NativePagination)
async def of_a_shared_queryset() -> list[BookRow]:
    await SHARED.alist()  # its rows are cached from now on
    return SHARED


class AuthorSerializer(Serializer):
    name: str


class BookSerializer(Serializer):
    id: int
    title: str
    author: AuthorSerializer


@api.get("/more/serializer")
@paginate(NativePagination)
async def of_a_serializer() -> list[BookSerializer]:  # without select_related()
    return Book.aobjects.order_by("-id")

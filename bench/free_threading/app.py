"""The API of the throughput run: 20 books with their authors, and one book with 2 ms of Python."""

from __future__ import annotations

import msgspec
from django_bolt import BoltAPI
from library.models import Book

api = BoltAPI()
ROUNDS = 40_000


class BookOut(msgspec.Struct):
    id: int
    title: str
    author: str


def out(book: Book) -> BookOut:
    return BookOut(id=book.pk, title=book.title, author=book.author.name)


def compute() -> int:
    total = 0
    for number in range(ROUNDS):
        total += number * number
    return total


@api.get("/ready")
async def ready() -> dict[str, bool]:
    return {"ready": True}


@api.get("/list/asyncopation")
async def list_asyncopation() -> list[BookOut]:
    books = Book.aobjects.select_related("author").order_by("-id")[:20]
    return [out(book) async for book in books]


@api.get("/list/django")
async def list_django() -> list[BookOut]:
    books = Book.objects.select_related("author").order_by("-id")[:20]
    return [out(book) async for book in books]


@api.get("/compute/asyncopation")
async def compute_asyncopation() -> dict[str, int]:
    count = await Book.aobjects.acount()
    return {"count": count, "total": compute()}

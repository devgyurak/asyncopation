"""Write micro-benchmark: ``asave(obj)`` and ``abulk_create()`` against Django's (ADR-0014).

Cases are named ``writes.<case>.<impl>``: ``save_insert`` saves a new ``Book``, ``save_update`` a loaded
one, ``bulk_create_1000`` inserts 1000 ``Tag`` rows. Every call runs in a block that is rolled back, so the
seed is unchanged and BEGIN / ROLLBACK are part of each number:

* ``core`` - Django's sync call in ``sync_to_async``, as ``obj.asave()`` runs it, in ``transaction.atomic()``.
* ``asyncopation`` - in ``async_atomic()``, left with an exception.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

type Op = Callable[[], Awaitable[Any]]

NAMES = ("save_insert", "save_update", "bulk_create_1000")
CASES = tuple(f"{name}.{impl}" for name in NAMES for impl in ("core", "asyncopation"))
BULK = 1000


class _RolledBack(Exception):
    """Leaves the block of the asyncopation cases, so that it rolls back."""


def known_suffixes() -> set[str]:
    return set(CASES)


def cases(pk: int) -> dict[str, Op]:
    """The ``writes.*`` cases; ``pk`` is the book ``save_update`` saves and whose author is reused."""
    from asgiref.sync import sync_to_async
    from django.db import transaction

    from asyncopation import asave, async_atomic
    from harness.catalog.models import Book, Tag

    loaded: list[Book] = []

    def template() -> Book:
        if not loaded:
            loaded.append(Book.objects.get(pk=pk))
        return loaded[0]

    def new_book(book: Book) -> Book:
        return Book(title="bench", author_id=book.author_id, price=1, pages=1)

    def new_tags() -> list[Tag]:
        return [Tag(name=f"bench-{n}") for n in range(BULK)]

    def core(write: Callable[[Book], Any]) -> Op:
        def call() -> None:
            with transaction.atomic():
                write(template())
                transaction.set_rollback(True)

        return lambda: sync_to_async(call)()

    def ours(write: Callable[[Book], Awaitable[Any]]) -> Op:
        async def call() -> None:
            book = loaded[0] if loaded else await sync_to_async(template)()
            try:
                async with async_atomic():
                    await write(book)
                    raise _RolledBack
            except _RolledBack:
                pass

        return call

    return {
        "writes.save_insert.core": core(lambda book: new_book(book).save()),
        "writes.save_insert.asyncopation": ours(lambda book: asave(new_book(book))),
        "writes.save_update.core": core(lambda book: book.save()),
        "writes.save_update.asyncopation": ours(asave),
        "writes.bulk_create_1000.core": core(lambda book: Tag.objects.bulk_create(new_tags())),
        "writes.bulk_create_1000.asyncopation": ours(
            lambda book: Tag.aobjects.abulk_create(new_tags())
        ),
    }

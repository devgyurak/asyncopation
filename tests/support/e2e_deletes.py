"""The ``authors/<pk>/delete/`` scenario seen from the test: what Django deletes, what the server did."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.db import transaction

from harness.catalog.models import Author, Book
from tests.support.seeded import in_sync


class _Undo(Exception):
    pass


@dataclass(frozen=True)
class Target:
    """An author with books, and what ``author.delete()`` answers for it."""

    pk: int
    total: int
    per_model: dict[str, int]


def _target() -> Target:
    author: Any = Author.objects.filter(books__isnull=False).order_by("pk").first()
    pk = author.pk
    deleted: Any = None
    try:
        with transaction.atomic():
            deleted = author.delete()
            raise _Undo
    except _Undo:
        pass
    return Target(pk, deleted[0], deleted[1])


async def author_to_delete() -> Target:
    return await in_sync(_target)


async def rows_left(pk: int) -> tuple[bool, bool]:
    """Whether the author, and any of its books, is still there."""
    return await in_sync(
        lambda: (
            Author.objects.filter(pk=pk).exists(),
            Book.objects.filter(author_id=pk).exists(),
        )
    )

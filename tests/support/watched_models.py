"""A model whose `post_init` handler reads `title`: user code that runs while an instance is built,
before `from_db()` sets its fetch mode (ADR-0010 Decision 1's mark). It reads the harness `Book`
table from a private app registry and is unmanaged: no table, no migration, no effect on the
harness catalog."""

from __future__ import annotations

import traceback
from typing import Any

from django.apps.registry import Apps
from django.db import models
from django.db.models import signals

from asyncopation import AFETCH_ONE, afetch, aq
from harness.catalog.models import Book

registry = Apps()


class WatchedBook(models.Model):
    title = models.CharField(max_length=200)
    author_id = models.IntegerField()

    class Meta:
        app_label = "watched"
        apps = registry
        managed = False
        db_table = Book._meta.db_table

    def __str__(self) -> str:
        return self.title


def _read_title(sender: Any, instance: Any, **kwargs: Any) -> None:
    instance.title  # noqa: B018 - user code reading a field `only()` may defer


signals.post_init.connect(_read_title, sender=WatchedBook)


def _error_of(exc: BaseException) -> tuple[str, bool]:
    """The error's type name, and whether the `post_init` handler was on its traceback."""
    frames = traceback.extract_tb(exc.__traceback__)
    return type(exc).__name__, any(frame.name == "_read_title" for frame in frames)


async def evaluation_error() -> tuple[str, bool] | None:
    """The error of ``aq(WatchedBook.objects.only("id")).alist()`` (its handler reads the deferred
    ``title`` of every row it builds), or None."""
    try:
        await aq(WatchedBook.objects.only("id").order_by("pk")[:2]).alist()
    except Exception as exc:
        return _error_of(exc)
    return None


async def afetch_error() -> tuple[str, bool] | None:
    """The error of ``afetch(book, "author_id", mode=AFETCH_ONE)`` on a book whose title is loaded:
    ``refresh_from_db``'s instance (``only("author_id")``) is built without it, and the handler
    reads it there; or None."""
    book = (await aq(WatchedBook.objects.order_by("pk")[:1]).alist())[0]
    del book.__dict__["author_id"]
    try:
        await afetch(book, "author_id", mode=AFETCH_ONE)
    except Exception as exc:
        return _error_of(exc)
    return None

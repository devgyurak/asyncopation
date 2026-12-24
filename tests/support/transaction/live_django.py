"""Django's own `a*` methods inside an `async_atomic` block (docs/guide/transactions.md): they save in a
thread, on Django's connection, so the block neither contains nor sees them."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from asgiref.sync import sync_to_async
from django.db import connections

from asyncopation import adelete, aq, asave, async_atomic
from harness.catalog.models import Author, Book, Publisher, Tag
from tests.support.live_backend import poll_server, statements_running

NAME = "in-the-block"


class Undo(Exception):
    """Rolls the block back."""


async def _rows() -> int:
    return await Publisher.aobjects.filter(name=NAME).acount()


async def close_django_s_connection() -> None:
    """In the thread its ``a*`` methods ran in: left open, it would keep the test database from being dropped."""
    await sync_to_async(connections.close_all)()


async def _saved() -> Any:
    return await Publisher.aobjects.acreate(name=NAME, country="KR")


# name -> the write, given a Publisher of that name (saved before the block, for the deletes)
WRITES: dict[str, Callable[[Any], Awaitable[Any]]] = {
    "asave(obj)": lambda obj: asave(Publisher(name=NAME, country="KR")),
    "aobjects.acreate()": lambda obj: Publisher.aobjects.acreate(name=NAME, country="KR"),
    "adelete(obj)": adelete,
    "obj.asave()": lambda obj: Publisher(name=NAME, country="KR").asave(),
    "objects.acreate()": lambda obj: Publisher.objects.acreate(name=NAME, country="KR"),
    "obj.adelete()": lambda obj: obj.adelete(),
}


async def rows_changed_by_a_rolled_back_block(write: str) -> int:
    """How many rows more (or fewer) there are after a block that ran ``write`` and was rolled back."""
    row = await _saved()
    before = await _rows()
    with contextlib.suppress(Undo):
        async with async_atomic():
            await WRITES[write](row)
            raise Undo
    return await _rows() - before


# name -> the write of Django's many-to-many manager, given the book, a tag it has and one it has not
TAG_WRITES: dict[str, Callable[[Any, Any, Any], Awaitable[Any]]] = {
    "aadd()": lambda book, old, new: book.tags.aadd(new),
    "aset()": lambda book, old, new: book.tags.aset([new]),
    "aremove()": lambda book, old, new: book.tags.aremove(old),
    "aclear()": lambda book, old, new: book.tags.aclear(),
}


async def tags_after_a_rolled_back_block(write: str) -> set[str]:
    """The tags of a book that had ``old`` after a block that ran ``write`` and was rolled back."""
    author = await Author.aobjects.acreate(name=NAME, email="in-the-block@example.com")
    book = await Book.aobjects.acreate(title=NAME, author=author, price=1, pages=1)
    old, new = [await Tag.aobjects.acreate(name=name) for name in ("old", "new")]
    await aq(Book.tags.through.objects).acreate(book=book, tag=old)
    with contextlib.suppress(Undo):
        async with async_atomic():
            await TAG_WRITES[write](book, old, new)
            raise Undo
    return {tag.name for tag in await aq(book.tags).alist()}


async def a_save_of_django_after_ours() -> tuple[bool, bool]:
    """``asave(obj)``, then ``obj.asave()`` of the same row in one block: whether Django's was done while the
    block was open, and whether its name is the one the row has in the end."""
    name = f"django-s-{uuid.uuid4().hex[:8]}"  # other sessions use the server too

    async def running() -> bool:
        return await statements_running(name) > 0

    row = await _saved()
    async with async_atomic():
        row.name = "ours"
        await asave(row)
        row.name = name
        task = asyncio.create_task(row.asave())
        await poll_server(running, within=10.0)  # its UPDATE is at the server, and stays there
        done = task.done()
    await task  # the lock is free now
    return done, (await aq(Publisher.objects).aget(pk=row.pk)).name == name

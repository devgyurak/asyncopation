"""Django's own `a*` methods inside an `async_atomic` block (docs/guide/transactions.md, ADR-0016): they run in a
thread, on Django's connection, outside the block. A write or a row lock raises there, a read warns."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
import warnings
from collections.abc import Awaitable, Callable
from typing import Any

from asgiref.sync import sync_to_async
from django.db import connections, transaction
from django.db.models.signals import post_delete, post_save

from asyncopation import (
    TransactionEscapeError,
    TransactionEscapeWarning,
    adelete,
    allow_django_connection,
    aq,
    asave,
    async_atomic,
)
from harness.catalog.models import Author, Book, Publisher, Restaurant, Tag
from harness.settings import VENDOR
from tests.support.live_backend import poll_server, statements_running
from tests.support.oracle_admin import waiting_for_a_row_of
from tests.support.transaction.live_sql import backend_pid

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


def _create_in_django_s_transaction() -> None:
    with transaction.atomic(), transaction.atomic():
        Publisher.objects.create(name=NAME, country="KR")


# name -> the write, given a Publisher of that name (saved before the block, for the deletes)
WRITES: dict[str, Callable[[Any], Awaitable[Any]]] = {
    "asave(obj)": lambda obj: asave(Publisher(name=NAME, country="KR")),
    "aobjects.acreate()": lambda obj: Publisher.aobjects.acreate(name=NAME, country="KR"),
    "adelete(obj)": adelete,
    "obj.asave()": lambda obj: Publisher(name=NAME, country="KR").asave(),
    "objects.acreate()": lambda obj: Publisher.objects.acreate(name=NAME, country="KR"),
    "objects.abulk_create()": lambda obj: Publisher.objects.abulk_create(
        [Publisher(name=NAME, country="KR")]
    ),
    "obj.adelete()": lambda obj: obj.adelete(),
    "qs.aupdate()": lambda obj: Publisher.objects.filter(pk=obj.pk).aupdate(name="other"),
    "sync_to_async(atomic)": lambda obj: sync_to_async(_create_in_django_s_transaction)(),
}


async def _undone(write: Awaitable[Any], allowed: bool) -> bool:
    """Runs ``write`` in a block that is rolled back: whether it was refused."""
    allowing = allow_django_connection() if allowed else contextlib.nullcontext()
    try:
        async with async_atomic():
            with allowing:
                await write
            raise Undo
    except TransactionEscapeError:
        return True
    except Undo:
        return False


async def rows_changed_by_a_rolled_back_block(
    write: str, *, allowed: bool = False
) -> tuple[bool, int]:
    """Whether ``write`` was refused in a block that was rolled back, and how many rows more (or fewer) there
    are after it."""
    row = await _saved()
    before = await _rows()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", TransactionEscapeWarning)  # what it reads before it writes
        refused = await _undone(WRITES[write](row), allowed)
    return refused, await _rows() - before


# name -> the write of Django's many-to-many manager, given the book, a tag it has and one it has not
TAG_WRITES: dict[str, Callable[[Any, Any, Any], Awaitable[Any]]] = {
    "aadd()": lambda book, old, new: book.tags.aadd(new),
    "aset()": lambda book, old, new: book.tags.aset([new]),
    "aremove()": lambda book, old, new: book.tags.aremove(old),
    "aclear()": lambda book, old, new: book.tags.aclear(),
}


async def tags_after_a_rolled_back_block(
    write: str, *, allowed: bool = False
) -> tuple[bool, set[str]]:
    """Whether ``write`` was refused in a block that was rolled back, and the tags of a book that had ``old``
    before it."""
    author = await Author.aobjects.acreate(name=NAME, email="in-the-block@example.com")
    book = await Book.aobjects.acreate(title=NAME, author=author, price=1, pages=1)
    old, new = [await Tag.aobjects.acreate(name=name) for name in ("old", "new")]
    await aq(Book.tags.through.objects).acreate(book=book, tag=old)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", TransactionEscapeWarning)  # what it reads before it writes
        refused = await _undone(TAG_WRITES[write](book, old, new), allowed)
    return refused, {tag.name for tag in await aq(book.tags).alist()}


async def a_save_of_django_after_ours() -> tuple[bool, bool]:
    """``asave(obj)``, then an allowed ``obj.asave()`` of the same row in one block: whether Django's was done while the
    block was open, and whether its name is the one the row has in the end."""
    name = f"django-s-{uuid.uuid4().hex[:8]}"  # other sessions use the server too

    async def running() -> bool:
        if VENDOR == "oracle":  # its statements do not have the values in their text
            return await waiting_for_a_row_of(session) > 0
        return await statements_running(name) > 0

    row = await _saved()
    async with async_atomic():
        session = await backend_pid()
        row.name = "ours"
        await asave(row)
        row.name = name
        with allow_django_connection():
            task = asyncio.create_task(row.asave())
            await poll_server(running, within=10.0)  # its UPDATE is at the server, and stays there
        done = task.done()
    await task  # the lock is free now
    return done, (await aq(Publisher.objects).aget(pk=row.pk)).name == name


def _lock(rows: Any) -> None:
    with transaction.atomic():
        rows.select_for_update().get()  # `first()` has a LIMIT, which Django refuses on Oracle


async def a_read_of_django_in_a_block(*, lock: bool) -> tuple[bool, list[str]]:
    """Whether a read of a row, with ``FOR UPDATE`` or without, was refused in a block, and what warned."""
    row = await _saved()
    rows = Publisher.objects.filter(pk=row.pk)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        read = sync_to_async(_lock)(rows) if lock else rows.afirst()
        refused = await _undone(read, allowed=False)
    return refused, [str(w.message) for w in caught if w.category is TransactionEscapeWarning]


async def _multi_table_save() -> None:
    await asave(Restaurant(name=NAME, serves_pizza=True))


# name -> a call of Asyncopation that sends a signal, given a saved Publisher
SENDERS: dict[str, tuple[Any, type, Callable[[Any], Awaitable[Any]]]] = {
    "adelete(obj)": (post_delete, Publisher, adelete),
    "aget_or_create()": (
        post_save,
        Author,
        lambda row: Author.aobjects.aget_or_create(name=NAME, defaults={"email": "a@b.example"}),
    ),
    "aupdate_or_create()": (
        post_save,
        Author,
        lambda row: Author.aobjects.aupdate_or_create({"email": "a@b.example"}, name=NAME),
    ),
    "asave(multi-table)": (post_save, Restaurant, lambda row: _multi_table_save()),
}


async def a_receiver_that_writes(sender: str, *, allowed: str = "") -> tuple[bool, int]:
    """A call of Asyncopation, in no block of the caller, with a synchronous receiver that writes a row on Django's
    connection: whether it was refused, and how many rows the receiver left. ``allowed`` says who allows it: the
    ``receiver`` or the ``caller``."""
    signal, model, call = SENDERS[sender]
    row = await _saved()

    def receiver(**kwargs: Any) -> None:
        with allow_django_connection() if allowed == "receiver" else contextlib.nullcontext():
            Tag.objects.create(name="audit")

    refused = False
    signal.connect(receiver, sender=model)
    try:
        with allow_django_connection() if allowed == "caller" else contextlib.nullcontext():
            await call(row)
    except TransactionEscapeError:
        refused = True
    finally:
        signal.disconnect(receiver, sender=model)
    return refused, await Tag.aobjects.filter(name="audit").acount()


async def rows_after_a_refused_delete() -> int:
    """``adelete(obj)`` whose receiver was refused: the rows of the table that are left."""
    await a_receiver_that_writes("adelete(obj)")
    return await Publisher.aobjects.filter(name=NAME).acount()


async def an_explain_of_django_in_a_block() -> tuple[bool, list[str]]:
    """``aexplain(analyze=True)`` of Django in a block: MariaDB's starts with ``ANALYZE``."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        refused = await _undone(Publisher.objects.all().aexplain(analyze=True), allowed=False)
    return refused, [str(w.message) for w in caught if w.category is TransactionEscapeWarning]

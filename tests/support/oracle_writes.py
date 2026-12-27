"""Writes whose result or error is particular to Oracle, by Django and by asyncopation (ADR-0024)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db import connection, transaction
from django.utils import timezone

from asyncopation import asave, async_atomic, on_commit
from harness.catalog.models import Author, Book, BookEdition, Comment
from tests.support.oracle_reads import LONG, MORE_THAN_A_LIST
from tests.support.seeded import in_sync
from tests.support.transaction.live_sql import current

type Error = tuple[str, str] | None
"""The class, and the numbers of the server's errors in the text."""


def _error(exc: Exception) -> Error:
    """Oracle names the statement and the values in some texts: only the codes are compared."""
    words = str(exc).replace("\n", " ").split()
    codes = [word.rstrip(":") for word in words if word.startswith("ORA-")]
    return type(exc).__name__, " ".join(dict.fromkeys(codes))


# -- long texts --------------------------------------------------------------------------------------
# A bind of up to 4000 bytes is an ordinary text for Django, a longer one a CLOB, which python-oracledb sends as a text too.
LONG_TEXTS = ["short", "x" * 4000, "x" * 4001, "가" * 1334, "가" * 4001, "x" * 32767]
LONGEST_TEXT = (
    "é😀" * 20000
)  # longer than a text may be in an expression, so only the write of one row takes it


FIRST_OBJECT = 10_000_000  # no row of the seed has such an `object_id`


def _comments(texts: list[str]) -> list[Comment]:
    """A new comment for each of ``texts``, numbered: `bulk_create()` gives no keys back on Oracle."""
    kind = ContentType.objects.get_for_model(Book)
    return [
        Comment(content_type=kind, object_id=number, body=text, created_at=timezone.now())
        for number, text in enumerate(texts, start=FIRST_OBJECT)
    ]


def _stored() -> list[str]:
    """The texts of the new comments."""
    rows = Comment.objects.filter(object_id__gte=FIRST_OBJECT).order_by("object_id")
    return list(rows.values_list("body", flat=True))


def _saved(texts: list[str]) -> list[Comment]:
    """A row for each of ``texts``, which has another text yet."""
    Comment.objects.bulk_create(_comments(["before"] * len(texts)))
    return list(Comment.objects.filter(object_id__gte=FIRST_OBJECT).order_by("object_id"))


async def _created_in_bulk(texts: list[str]) -> None:
    await Comment.aobjects.abulk_create(await in_sync(lambda: _comments(texts)))


async def _created_one_by_one(texts: list[str]) -> None:
    for comment in await in_sync(lambda: _comments(texts)):
        await asave(comment)


async def _updated_in_bulk(texts: list[str]) -> None:
    comments = await in_sync(lambda: _saved(texts))
    for comment, text in zip(comments, texts, strict=True):
        comment.body = text
    await Comment.aobjects.abulk_update(comments, ["body"])


async def _updated_one_by_one(texts: list[str]) -> None:
    comments = await in_sync(lambda: _saved(texts))
    for comment, text in zip(comments, texts, strict=True):
        await Comment.aobjects.filter(pk=comment.pk).aupdate(body=text)


LONG_TEXT_WRITES: dict[str, Callable[[list[str]], Awaitable[None]]] = {
    "abulk_create": _created_in_bulk,
    "abulk_update": _updated_in_bulk,
    "asave": _created_one_by_one,
    "aupdate": _updated_one_by_one,
}


async def stored_by(write: str, texts: list[str]) -> list[str]:
    """What the server has after ``write`` of ``texts``."""
    await LONG_TEXT_WRITES[write](texts)
    return await in_sync(_stored)


def _with_the_longest_text() -> list[Comment]:
    """The first comments of the seed, with other texts."""
    comments = list(Comment.objects.order_by("pk")[:2])
    for comment in comments:
        comment.body = LONGEST_TEXT
    return comments


# -- errors ------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Failure:
    at_the_statement: Error
    at_the_end_of_the_block: Error
    rows_left: bool
    """Whether the block changed anything."""
    hooks: list[str]
    goes_on: int
    """What the next statement answers."""


def _missing_author() -> int:
    return Author.objects.order_by("-pk").values_list("pk", flat=True)[0] + 1000


def _editions() -> list[BookEdition]:
    return [BookEdition(pk=(n, 1), isbn=f"{n}") for n in range(1, MORE_THAN_A_LIST + 1)]


BOOK = {"title": "failure", "price": 1, "pages": 1}
DJANGO_S: dict[str, Callable[[], Any]] = {
    "missing-parent": lambda: Book.objects.create(author_id=_missing_author(), **BOOK),
    "child-left": lambda: _raw("DELETE FROM catalog_author"),
    "null-in-a-number": lambda: Book.objects.update(pages=None),
    "null-in-a-new-row": lambda: Book.objects.create(author_id=None, **BOOK),
    "more-composite-keys-than-a-list-takes": lambda: BookEdition.objects.bulk_update(
        _editions(), ["isbn"]
    ),
    "longest-text-in-new-rows": lambda: Comment.objects.bulk_create(
        _comments([LONGEST_TEXT, "short"])
    ),
    "longest-text-in-rows": lambda: Comment.objects.bulk_update(_with_the_longest_text(), ["body"]),
}


def _raw(sql: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(sql)


async def _with_a_missing_author() -> None:
    missing = await in_sync(_missing_author)
    await Book.aobjects.acreate(author_id=missing, **BOOK)


async def _longest_text_in_rows() -> None:
    comments = await in_sync(_with_the_longest_text)
    await Comment.aobjects.abulk_update(comments, ["body"])


OURS: dict[str, Callable[[], Awaitable[Any]]] = {
    "missing-parent": _with_a_missing_author,
    "child-left": lambda: current().execute("DELETE FROM catalog_author", None),
    "null-in-a-number": lambda: Book.aobjects.aupdate(pages=None),
    "null-in-a-new-row": lambda: Book.aobjects.acreate(author_id=None, **BOOK),
    "more-composite-keys-than-a-list-takes": lambda: BookEdition.aobjects.abulk_update(
        _editions(), ["isbn"]
    ),
    "longest-text-in-new-rows": lambda: _created_in_bulk([LONGEST_TEXT, "short"]),
    "longest-text-in-rows": _longest_text_in_rows,
}


def _counts() -> tuple[int, int, int]:
    return Author.objects.count(), Book.objects.count(), Comment.objects.count()


def _django_s_failure(name: str) -> Failure:
    before, hooks = _counts(), []
    statement = end = None
    try:
        with transaction.atomic():
            transaction.on_commit(lambda: hooks.append("ran"))
            try:
                DJANGO_S[name]()
            except Exception as exc:
                statement = _error(exc)
                raise
    except Exception as exc:
        end = _error(exc)
    return Failure(statement, end, _counts() != before, hooks, Book.objects.count())


async def _our_failure(name: str) -> Failure:
    before, hooks = await in_sync(_counts), []
    statement = end = None
    try:
        async with async_atomic():
            await on_commit(lambda: hooks.append("ran"))
            try:
                await OURS[name]()
            except Exception as exc:
                statement = _error(exc)
                raise
    except Exception as exc:
        end = _error(exc)
    changed = await in_sync(_counts) != before
    return Failure(statement, end, changed, hooks, await Book.aobjects.acount())


async def failures(name: str) -> tuple[Failure, Failure]:
    """Case ``name`` in a block of its own: Django's, ours."""
    return await in_sync(lambda: _django_s_failure(name)), await _our_failure(name)


# -- a deletion with more keys than one list takes ---------------------------------------------------
class _Undo(Exception):
    pass


def _long_author_s_deletion() -> Any:
    deleted = None
    try:
        with transaction.atomic():
            deleted = Author.objects.filter(name__startswith=LONG).delete()
            raise _Undo
    except _Undo:
        return deleted


async def deletions_of_many() -> tuple[Any, Any, int]:
    """What the deletion of more authors than one list takes keys answers, of Django and of ours, and how many are left."""
    django = await in_sync(_long_author_s_deletion)
    ours = await Author.aobjects.filter(name__startswith=LONG).adelete()
    left = await in_sync(Author.objects.filter(name__startswith=LONG).count)
    return django, ours, left

"""Writes whose result or error is particular to Oracle, by Django and by asyncopation (ADR-0024)."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db import connection, models, transaction
from django.db.models import Sum
from django.test.utils import isolate_apps
from django.utils import timezone

from asyncopation import asave, async_atomic, on_commit
from asyncopation.testing import capture_queries
from harness.catalog.models import Author, Book, BookEdition, Comment
from tests.support.capture.counts import fresh_capture
from tests.support.capture.parity import shape
from tests.support.oracle_reads import LONG, MORE_THAN_A_LIST
from tests.support.raw import CASES_RETURNING
from tests.support.seeded import in_sync
from tests.support.transaction.live_sql import ALIAS, current, error_class

type Error = tuple[str, str] | None
"""The class (`error_class`), and the numbers of the server's errors in the text."""


def _error(exc: Exception) -> Error:
    """Oracle names the statement and the values in some texts: only the codes are compared."""
    words = str(exc).replace("\n", " ").split()
    codes = [word.rstrip(":") for word in words if word.startswith("ORA-")]
    return error_class(exc), " ".join(dict.fromkeys(codes))


# -- long texts --------------------------------------------------------------------------------------
# A bind of up to 4000 bytes is an ordinary text for Django, a longer one a CLOB, which python-oracledb sends as a text too.
LONG_TEXTS = ["short", "x" * 4000, "x" * 4001, "가" * 1334, "가" * 4001, "가" * 10922, "x" * 32767]
LONGEST_TEXT = "é😀" * 20000
"""Longer than a text may be in an expression."""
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


async def _created(texts: list[str]) -> None:
    for comment in await in_sync(lambda: _comments(texts)):
        await Comment.aobjects.acreate(
            content_type=comment.content_type,
            object_id=comment.object_id,
            body=comment.body,
            created_at=comment.created_at,
        )


async def _saved_one_by_one(texts: list[str]) -> None:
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
    "acreate": _created,
    "asave": _saved_one_by_one,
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


with isolate_apps():

    class Letter(models.Model):
        """Its key is its own, so an INSERT returns no column: Django writes one row as it writes many."""

        code = models.CharField(max_length=20, primary_key=True)
        body = models.TextField()

        class Meta:
            app_label = "catalog"
            db_table = f"asyncopation_letter_{uuid.uuid4().hex[:8]}"  # a run that was stopped leaves its own

        def __str__(self) -> str:
            return self.code


@contextmanager
def table_of_letters() -> Generator[None]:
    with connection.schema_editor() as editor:
        editor.create_model(Letter)
    try:
        yield
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(Letter)


async def letters_stored(texts: list[str]) -> list[str]:
    """What the server has after ``asave()`` of a letter for each of ``texts``."""
    for number, text in enumerate(texts):
        await asave(Letter(code=f"{number}", body=text))
    return await in_sync(
        lambda: list(Letter.objects.order_by("code").values_list("body", flat=True))
    )


# -- errors ------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Failure:
    at_the_statement: Error
    at_the_end_of_the_block: Error
    rows_left: bool
    """Whether the block changed anything."""
    hooks: list[str]
    """The hooks that ran when the block had ended."""
    hooks_later: list[str]
    """The same, after one more block without a hook."""
    goes_on: int
    """What the next statement answers."""
    calls: list[str] = field(compare=False)
    """The types of the captured statements of the block, with those that look for its values."""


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
    "one-byte-too-many": lambda: Comment.objects.bulk_create(_comments(["x" * 32768, "short"])),
    "too-many-bytes-in-few-characters": lambda: Comment.objects.bulk_create(
        _comments(["가" * 10923, "short"])
    ),
    "raw-deletion-that-returns-rows": lambda: list(CASES_RETURNING["delete"].django()),
    "longest-text-in-rows": lambda: Comment.objects.bulk_update(_with_the_longest_text(), ["body"]),
    "longest-text-with-a-key-of-its-own": lambda: Letter(code="long", body=LONGEST_TEXT).save(),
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
    "one-byte-too-many": lambda: _created_in_bulk(["x" * 32768, "short"]),
    "too-many-bytes-in-few-characters": lambda: _created_in_bulk(["가" * 10923, "short"]),
    "raw-deletion-that-returns-rows": lambda: CASES_RETURNING["delete"].ours().alist(),
    "longest-text-in-rows": _longest_text_in_rows,
    "longest-text-with-a-key-of-its-own": lambda: asave(Letter(code="long", body=LONGEST_TEXT)),
}


def _rows() -> tuple[Any, ...]:
    """What the refused writes would have changed."""
    return (
        Author.objects.count(),
        Book.objects.aggregate(rows=models.Count("pk"), pages=Sum("pages")),
        list(BookEdition.objects.order_by("pk").values_list("isbn", flat=True)),
        list(Comment.objects.order_by("pk").values_list("body", flat=True)),
    )


def _django_s_failure(name: str) -> Failure:
    before, hooks = _rows(), []
    statement = end = None
    with fresh_capture(ALIAS) as captured:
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
    calls = [shape(query["sql"]) for query in captured]
    ran = list(hooks)
    changed, count = _rows() != before, Book.objects.count()
    with transaction.atomic():
        pass
    return Failure(statement, end, changed, ran, hooks, count, calls)


async def _our_failure(name: str) -> Failure:
    before, hooks = await in_sync(_rows), []
    statement = end = None
    with capture_queries(ALIAS) as captured:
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
    calls = [shape(query.sql) for query in captured]
    ran = list(hooks)
    changed, count = await in_sync(_rows) != before, await Book.aobjects.acount()
    async with async_atomic():
        pass
    return Failure(statement, end, changed, ran, hooks, count, calls)


async def failures(name: str) -> tuple[Failure, Failure]:
    """Case ``name`` in a block of its own: Django's, ours."""
    return await in_sync(lambda: _django_s_failure(name)), await _our_failure(name)


# -- composite keys in batches ------------------------------------------------------------------------
def _new_editions() -> list[BookEdition]:
    """More editions of one book than one list takes keys."""
    book = Book.objects.order_by("pk")[0]
    BookEdition.objects.bulk_create(
        BookEdition(book=book, number=number, isbn=f"a{number}")
        for number in range(1000, 1000 + MORE_THAN_A_LIST)
    )
    return list(BookEdition.objects.filter(book=book, number__gte=1000))


def _renamed(editions: list[BookEdition], letter: str) -> list[BookEdition]:
    for edition in editions:
        edition.isbn = f"{letter}{edition.number}"
    return editions


async def updated_in_batches(size: int) -> tuple[int, int, int]:
    """More rows with a composite key than one list takes, updated in batches of ``size``: how many Django and we say,
    and how many have our value in the end."""
    editions = await in_sync(_new_editions)
    django = await in_sync(
        lambda: BookEdition.objects.bulk_update(_renamed(editions, "b"), ["isbn"], batch_size=size)
    )
    ours = await BookEdition.aobjects.abulk_update(
        _renamed(editions, "c"), ["isbn"], batch_size=size
    )
    return django, ours, await in_sync(BookEdition.objects.filter(isbn__startswith="c").count)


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

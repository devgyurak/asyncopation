"""``aiterator()`` over a recording driver (no database): what it streams, how it groups the
instances, and what an early end leaves behind."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from typing import Any

from django.db.models import FETCH_ONE, Prefetch  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.query import ModelIterable

from asyncopation import aq
from asyncopation.connection.executor import pin
from harness.catalog.models import Author, Book
from tests.support.engine.evaluate import ALIAS, CompileEnv
from tests.support.engine.prefetching import BOOK_ROWS, slim_books
from tests.support.engine.scopeless import AUTHOR_ROWS
from tests.support.executors.fakes import Hold


@dataclass(frozen=True)
class Iteration:
    pks: list[int]
    peers: list[int]
    """For each instance, how many peers it shares its list with (itself included)."""
    modes: set[str]
    kinds: list[str]
    """The driver calls, in order."""


def _iteration(env: CompileEnv, rows: list[Any]) -> Iteration:
    return Iteration(
        [row.pk for row in rows],
        [len(row._state.peers) for row in rows],
        {type(row._state.fetch_mode).__name__ for row in rows},
        [statement.kind for statement in env.default.statements],
    )


async def iterate_books(env: CompileEnv, *lookups: str, pinned: bool = False) -> Iteration:
    """Three books read two at a time."""
    env.default.queue(list(BOOK_ROWS))
    for _ in lookups * 2:
        env.default.queue(list(AUTHOR_ROWS))
    queryset = aq(slim_books(*lookups))
    async with pin(ALIAS) if pinned else contextlib.nullcontext():
        rows = [book async for book in queryset.aiterator(chunk_size=2)]
    return _iteration(env, rows)


async def iterate_locked_books(env: CompileEnv, *, pinned: bool) -> tuple[list[int], str]:
    """``aiterator()`` of a ``select_for_update()``: (the pks, the error type)."""
    env.default.queue(list(BOOK_ROWS))
    pks: list[int] = []
    try:
        async with pin(ALIAS) if pinned else contextlib.nullcontext():
            async for book in aq(slim_books().select_for_update()).aiterator():
                pks.append(book.pk)
    except Exception as exc:
        return pks, type(exc).__name__
    return pks, "none"


async def modes_of_prefetched_books(env: CompileEnv) -> set[str]:
    """The modes of the books an ``aiterator()`` prefetches through a QuerySet in ``FETCH_ONE``."""
    books = Book.objects.only("title", "author").fetch_mode(FETCH_ONE)  # ty: ignore[missing-attribute] - missing from django-types
    env.default.queue([(10, "ann"), (11, "bob")])
    env.default.queue(list(BOOK_ROWS))
    authors = Author.objects.only("name").prefetch_related(Prefetch("books", books, to_attr="held"))
    loaded = [book async for author in aq(authors).aiterator() for book in author.held]
    return {type(book._state.fetch_mode).__name__ for book in loaded}


async def iterate_an_evaluated_queryset(env: CompileEnv) -> tuple[Iteration, int]:
    """``aiterator()`` of a QuerySet evaluated in ``FETCH_ONE``: it queries again; the number of rows
    left in the result cache."""
    queryset = slim_books().fetch_mode(FETCH_ONE)
    queryset._result_cache = [Book(pk=99)]
    env.default.queue(list(BOOK_ROWS))
    rows = [book async for book in aq(queryset).aiterator()]
    return _iteration(env, rows), len(queryset._result_cache)


async def iterate_a_prefetched_queryset(env: CompileEnv) -> tuple[Iteration, list[str]]:
    """``aiterator()`` of a wrapper that ``alist()`` evaluated and prefetched, then the names of the
    authors its books hold."""
    queryset = aq(slim_books("author"))
    env.default.queue(list(BOOK_ROWS))
    env.default.queue(list(AUTHOR_ROWS))
    await queryset.alist()
    before = len(env.default.statements)
    env.default.queue(list(BOOK_ROWS))
    env.default.queue(list(AUTHOR_ROWS))
    rows = [book async for book in queryset.aiterator()]
    outcome = _iteration(env, rows)
    again = Iteration(outcome.pks, outcome.peers, outcome.modes, outcome.kinds[before:])
    return again, [book.author.name for book in rows]


async def refused_iteration(env: CompileEnv, kind: str) -> tuple[str, str, bool]:
    """(error type, message, whether the driver was opened) of an iteration that cannot start."""
    queryset = slim_books()
    chunk_size = {"zero": 0, "negative": -1}.get(kind, 2)
    if kind == "own-iterable":
        queryset._iterable_class = type("OwnIterable", (ModelIterable,), {})
    try:
        await anext(aq(queryset).aiterator(chunk_size))
    except Exception as exc:
        return type(exc).__name__, str(exc), env.default.opened
    return "none", "", env.default.opened


@dataclass(frozen=True)
class Ended:
    streams_open: int
    in_flight: int
    cancelled: bool


async def close_early(env: CompileEnv) -> Ended:
    env.default.queue(list(BOOK_ROWS))
    async with contextlib.aclosing(aq(slim_books()).aiterator(chunk_size=2)) as rows:
        await anext(rows)
    return Ended(env.default.streams_open, env.default.in_flight(), False)


async def cancel_while_reading(env: CompileEnv) -> Ended:
    """Cancelled while it waits for its first chunk."""
    env.default.queue(list(BOOK_ROWS))
    hold = env.default.chunk_hold = Hold()

    async def read() -> None:
        async for _book in aq(slim_books()).aiterator(chunk_size=2):
            pass

    task = asyncio.ensure_future(read())
    await hold.wait_entered()
    task.cancel()
    await asyncio.wait([task])
    return Ended(env.default.streams_open, env.default.in_flight(), task.cancelled())

"""Transactions from eight threads whose event loops come and go: `python -m bench.free_threading.correctness`.

Every run commits an author with a book, rolls a second book back, adds one to a row that all runs share, reads the
author's books and races the other threads for a shared name. Django's own ORM checks what was committed. Exits with 1 when a result is wrong or anything raised.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import sys
import threading
import traceback
import uuid

import django

django.setup()

from django.contrib.auth.models import User  # noqa: E402
from library.models import Author, Book  # noqa: E402

import asyncopation  # noqa: E402
from asyncopation import aq, async_atomic  # noqa: E402

THREADS, LOOPS, TASKS = 8, 6, 20
RUN = uuid.uuid4().hex[:8]
problems: collections.Counter[str] = collections.Counter()
shared: list[tuple[int, int]] = []
lock = threading.Lock()


class RolledBack(Exception):
    pass


def note(problem: str) -> None:
    with lock:
        problems[problem] += 1


async def scenario(user: User, number: int, counter_pk: int) -> None:
    name = f"{RUN} {uuid.uuid4().hex}"
    async with async_atomic():
        author, _ = await Author.aobjects.aget_or_create(name=name)
        await Book.aobjects.acreate(title=name, author=author, added_by=user)
    try:
        async with async_atomic():
            await Book.aobjects.acreate(title="rolled back", author=author, added_by=user)
            raise RolledBack
        note("an exception did not leave the block")
    except RolledBack:
        pass
    async with async_atomic():  # every run adds one to the same row
        counter = await Book.aobjects.select_for_update().aget(pk=counter_pk)
        await Book.aobjects.filter(pk=counter_pk).aupdate(title=str(int(counter.title) + 1))
    books = await Book.aobjects.select_related("author").filter(author__name=name).alist()
    if [(book.title, book.author.name) for book in books] != [(name, name)]:
        note(f"wrong rows: {books!r}")
    same, _ = await Author.aobjects.aget_or_create(name=f"{RUN} shared {number}")
    shared.append((number, same.pk))


async def one_loop(loop: int, counter_pk: int) -> None:
    await asyncopation.setup()
    user = await aq(User.objects).aget(username="ada")
    numbers = range(loop * TASKS, (loop + 1) * TASKS)
    done = await asyncio.gather(
        *(scenario(user, n, counter_pk) for n in numbers), return_exceptions=True
    )
    for error in done:
        if error is not None:
            note(f"{type(error).__name__}: {error}")
    await asyncopation.close()


def thread(counter_pk: int) -> None:
    try:
        for loop in range(LOOPS):
            asyncio.run(one_loop(loop, counter_pk))
    except BaseException:
        note(traceback.format_exc())


def main() -> int:
    logging.disable(logging.CRITICAL)
    author = Author.objects.create(name=f"{RUN} counter")
    counter = Book.objects.create(
        title="0", author=author, added_by=User.objects.get(username="ada")
    )
    threads = [threading.Thread(target=thread, args=[counter.pk]) for _ in range(THREADS)]
    for item in threads:
        item.start()
    for item in threads:
        item.join()
    if len(set(shared)) != LOOPS * TASKS:
        problems["a shared name has two rows, or a run is missing"] += 1
    runs = THREADS * LOOPS * TASKS
    counter.refresh_from_db()
    books = Book.objects.filter(author__name__startswith=RUN).exclude(pk=counter.pk)
    committed = {
        "runs": len(shared),
        "additions": int(counter.title),
        "books": books.filter(title__startswith=RUN).count(),
    }
    problems.update(f"{key}: {n} of {runs}" for key, n in committed.items() if n != runs)
    if extra := books.exclude(title__startswith=RUN).count():
        note(f"{extra} books that were rolled back are there")
    Author.objects.filter(name__startswith=RUN).delete()
    gil = getattr(sys, "_is_gil_enabled", lambda: True)()
    print(
        f"Python {sys.version.split()[0]}, GIL {'on' if gil else 'off'}: {len(shared)} runs, {dict(problems)}"
    )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

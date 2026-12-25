"""Transactions from eight threads whose event loops come and go: `python -m bench.free_threading.correctness`.

Every run commits an author with a book, rolls a second book back, reads the author's books and races the
other threads for a shared name. Exits with 1 when a result is wrong or anything raised.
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


class RolledBack(Exception):
    pass


async def scenario(user: User, number: int) -> None:
    name = f"{RUN} {uuid.uuid4().hex}"
    async with async_atomic():
        author, _ = await Author.aobjects.aget_or_create(name=name)
        await Book.aobjects.acreate(title=name, author=author, added_by=user)
    try:
        async with async_atomic():
            await Book.aobjects.acreate(title="rolled back", author=author, added_by=user)
            raise RolledBack
    except RolledBack:
        pass
    books = await Book.aobjects.select_related("author").filter(author__name=name).alist()
    if [(book.title, book.author.name) for book in books] != [(name, name)]:
        problems[f"wrong rows: {books!r}"] += 1
    same, _ = await Author.aobjects.aget_or_create(name=f"{RUN} shared {number}")
    shared.append((number, same.pk))


async def one_loop(loop: int) -> None:
    await asyncopation.setup()
    user = await aq(User.objects).aget(username="ada")
    numbers = range(loop * TASKS, (loop + 1) * TASKS)
    done = await asyncio.gather(*(scenario(user, n) for n in numbers), return_exceptions=True)
    problems.update(f"{type(error).__name__}: {error}" for error in done if error is not None)
    await asyncopation.close()


def thread() -> None:
    try:
        for loop in range(LOOPS):
            asyncio.run(one_loop(loop))
    except BaseException:
        problems[traceback.format_exc()] += 1


def main() -> int:
    logging.disable(logging.CRITICAL)
    threads = [threading.Thread(target=thread) for _ in range(THREADS)]
    for item in threads:
        item.start()
    for item in threads:
        item.join()
    if len(set(shared)) != LOOPS * TASKS:
        problems["a shared name has two rows, or a run is missing"] += 1
    Author.objects.filter(name__startswith=RUN).delete()
    gil = getattr(sys, "_is_gil_enabled", lambda: True)()
    print(
        f"Python {sys.version.split()[0]}, GIL {'on' if gil else 'off'}: {len(shared)} runs, {dict(problems)}"
    )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

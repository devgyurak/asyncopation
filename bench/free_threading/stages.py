"""How each stage of a query scales with threads, each with an event loop of its own.

`python -m bench.free_threading.stages` prints, per stage, the operations per second of one thread and the factor
over it with 2, 4 and 8 threads: the median of three rounds and their range. Without a GIL a factor below 1 means
that the threads hold each other up. The CPUs in use with 4 threads tell how: near 4 they work, below 1 they wait.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import statistics
import sys
import textwrap
import threading
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager, nullcontext
from typing import Any

import django

django.setup()

import psycopg  # noqa: E402
from django.conf import settings  # noqa: E402
from django.db.models.sql import query as query_module  # noqa: E402
from django.utils import tree  # noqa: E402
from library.models import Book  # noqa: E402

import asyncopation  # noqa: E402
from asyncopation import declare  # noqa: E402

THREADS = (1, 2, 4, 8)
ROUNDS, SECONDS = 3, 1.0
SQL = (
    "SELECT b.id, b.title, b.author_id, b.added_by_id, a.id, a.name FROM library_book b"
    " JOIN library_author a ON a.id = b.author_id ORDER BY b.id DESC LIMIT 20"
)
FIELDS = [field.attname for field in Book._meta.concrete_fields]
type Operation = Callable[[], Awaitable[Any]]
type Stage = Callable[[], AbstractAsyncContextManager[Operation]]


def queryset(manager: Any = Book.objects) -> Any:
    return manager.select_related("author").order_by("-id")[:20]


DECLARED = declare(queryset())


class Empty:
    pass


class Other:
    pass


def without_io(function: Callable[[], object]) -> Stage:
    @asynccontextmanager
    async def stage() -> AsyncGenerator[Operation]:
        async def operation() -> None:
            function()

        yield operation

    return stage


def python() -> None:
    total = 0
    for number in range(2000):
        total += number * number


def meta() -> None:
    for _ in range(50):
        Book._meta.concrete_fields  # noqa: B018


def change_class() -> None:
    for _ in range(20):
        obj = Empty()
        obj.__class__ = Other


def instances() -> None:
    for number in range(20):
        Book.from_db("default", FIELDS, (number, "title", 1, 1))


@asynccontextmanager
async def driver() -> AsyncGenerator[Operation]:
    config = settings.DATABASES["default"]
    async with await psycopg.AsyncConnection.connect(
        host=config["HOST"],
        user=config["USER"],
        password=config["PASSWORD"],
        dbname=config["NAME"],
        autocommit=True,
    ) as connection:

        async def operation() -> None:
            await (await connection.execute(SQL)).fetchall()

        yield operation


@asynccontextmanager
async def alist() -> AsyncGenerator[Operation]:
    await asyncopation.setup()
    yield lambda: queryset(Book.aobjects).alist()
    await asyncopation.close()


@asynccontextmanager
async def declared() -> AsyncGenerator[Operation]:
    await asyncopation.setup()
    yield DECLARED.alist
    await asyncopation.close()


def rebuilt(function: Any, module: Any, old: str, new: str) -> Any:
    source = textwrap.dedent(inspect.getsource(function)).replace("@classmethod\n", "")
    if source.count(old) != 1:
        raise RuntimeError(f"{function.__qualname__} of this Django does not contain: {old}")
    namespace: dict[str, Any] = {}
    exec(source.replace(old, new), vars(module), namespace)
    return namespace[function.__name__]


@contextmanager
def without_changing_classes() -> Generator[None]:
    """Django with its two `obj.__class__ = ...` of a query replaced, to see what they cost. In this process only."""
    clone, create = query_module.Query.clone, tree.Node.__dict__["create"]
    node: Any = tree.Node
    query_module.Query.clone = rebuilt(
        clone,
        query_module,
        "obj = Empty()\n    obj.__class__ = self.__class__\n",
        "obj = object.__new__(self.__class__)\n",
    )
    node.create = classmethod(
        rebuilt(
            create.__func__,
            tree,
            "obj = Node(children, connector or cls.default, negated)\n    obj.__class__ = cls\n",
            "obj = object.__new__(cls)\n    Node.__init__(obj, children, connector or cls.default, negated)\n",
        )
    )
    try:
        yield
    finally:
        query_module.Query.clone, node.create = clone, create


compiled = without_io(lambda: queryset().query.sql_with_params())
STAGES: tuple[tuple[str, Stage, Callable[[], Any]], ...] = (
    ("plain Python loop", without_io(python), nullcontext),
    ("execute and fetch (psycopg)", driver, nullcontext),
    ("change the class of 20 objects", without_io(change_class), nullcontext),
    ("read `Model._meta` 50 times", without_io(meta), nullcontext),
    ("20 model instances (Django)", without_io(instances), nullcontext),
    ("build a QuerySet (Django)", without_io(queryset), nullcontext),
    ("build and compile to SQL (Django)", compiled, nullcontext),
    ("the same, no class changed", compiled, without_changing_classes),
    ("whole query, `alist()`", alist, nullcontext),
    ("the same, no class changed", alist, without_changing_classes),
    ("whole query, declared", declared, nullcontext),
)


def rate(stage: Stage, threads: int) -> tuple[float, float]:
    """Operations per second and CPUs in use while all threads work. Setting up and closing are not timed."""
    barrier = threading.Barrier(threads)
    done: list[tuple[int, float, float]] = []
    cpu: list[float] = []

    async def work() -> None:
        async with stage() as operation:
            for _ in range(5):
                await operation()
            barrier.wait()
            count, start = 0, time.perf_counter()
            used = time.process_time()
            while (now := time.perf_counter()) - start < SECONDS:
                await operation()
                count += 1
            cpu.append((time.process_time() - used) / (now - start))
            done.append((count, start, now))
            barrier.wait()  # nobody closes while another one is timed

    def thread() -> None:
        try:
            asyncio.run(work())
        except BaseException:
            barrier.abort()
            raise

    workers = [threading.Thread(target=thread) for _ in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    if len(done) != threads:
        raise RuntimeError("a thread failed")
    return sum(count / (end - start) for count, start, end in done), statistics.median(cpu)


def main() -> None:
    logging.disable(logging.CRITICAL)
    gil = getattr(sys, "_is_gil_enabled", lambda: True)()
    print(f"Python {sys.version.split()[0]}, GIL {'on' if gil else 'off'}")
    for name, stage, patch in STAGES:
        with patch():
            rounds = [[rate(stage, threads) for threads in THREADS] for _ in range(ROUNDS)]
        single = [cells[0][0] for cells in rounds]
        row = [
            name,
            f"{statistics.median(single):,.0f} ({min(single):,.0f}-{max(single):,.0f})",
        ]
        for index in range(1, len(THREADS)):
            factors = [cells[index][0] / cells[0][0] for cells in rounds]
            row.append(f"{statistics.median(factors):.2f}x ({min(factors):.2f}-{max(factors):.2f})")
        row.append(f"{statistics.median(cells[THREADS.index(4)][1] for cells in rounds):.1f}")
        print(f"| {' | '.join(row)} |", flush=True)


if __name__ == "__main__":
    main()

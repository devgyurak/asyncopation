"""How each stage of a query scales with threads, each with an event loop of its own.

`python -m bench.free_threading.stages` prints operations per second with 1, 2, 4 and 8 threads (the median
of three rounds) and the factor over one thread. Without a GIL a factor below 1 means that the threads
hold each other up.
"""

from __future__ import annotations

import asyncio
import logging
import statistics
import sys
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any

import django

django.setup()

import psycopg  # noqa: E402
from django.conf import settings  # noqa: E402
from library.models import Book  # noqa: E402

import asyncopation  # noqa: E402

THREADS = (1, 2, 4, 8)
ROUNDS = 3
SQL = (
    "SELECT b.id, b.title, b.author_id, b.added_by_id, a.id, a.name FROM library_book b"
    " JOIN library_author a ON a.id = b.author_id ORDER BY b.id DESC LIMIT 20"
)
FIELDS = [field.attname for field in Book._meta.concrete_fields]
type Stage = Callable[[int], Awaitable[None]]


def queryset() -> Any:
    return Book.objects.select_related("author").order_by("-id")[:20]


async def python(times: int) -> None:
    for _ in range(times):
        total = 0
        for number in range(2000):
            total += number * number


async def meta(times: int) -> None:
    for _ in range(times):
        for _ in range(50):
            Book._meta.concrete_fields  # noqa: B018


async def build(times: int) -> None:
    for _ in range(times):
        queryset()


async def compile_sql(times: int) -> None:
    for _ in range(times):
        queryset().query.sql_with_params()


async def instances(times: int) -> None:
    for _ in range(times):
        for number in range(20):
            Book.from_db("default", FIELDS, (number, "title", 1, 1))


async def driver(times: int) -> None:
    config = settings.DATABASES["default"]
    async with await psycopg.AsyncConnection.connect(
        host=config["HOST"],
        user=config["USER"],
        password=config["PASSWORD"],
        dbname=config["NAME"],
        autocommit=True,
    ) as connection:
        for _ in range(times):
            await (await connection.execute(SQL)).fetchall()


async def alist(times: int) -> None:
    for _ in range(times):
        await Book.aobjects.select_related("author").order_by("-id")[:20].alist()
    await asyncopation.close()


STAGES: tuple[tuple[str, Stage, int], ...] = (
    ("plain Python loop", python, 4000),
    ("read Model._meta 50 times", meta, 10_000),
    ("build a QuerySet (Django)", build, 3000),
    ("build and compile to SQL (Django)", compile_sql, 1000),
    ("20 model instances (Django)", instances, 3000),
    ("execute and fetch (psycopg)", driver, 1500),
    ("whole query (alist)", alist, 500),
)


def rate(stage: Stage, times: int, threads: int) -> float:
    """Timed inside the threads: with a GIL, the main thread would start its clock late."""
    start = threading.Barrier(threads)
    begins: list[float] = []
    ends: list[float] = []

    async def work() -> None:
        await stage(2)
        start.wait()
        begins.append(time.perf_counter())
        await stage(times)
        ends.append(time.perf_counter())

    workers = [threading.Thread(target=lambda: asyncio.run(work())) for _ in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    return times * threads / (max(ends) - min(begins))


def main() -> None:
    logging.disable(logging.CRITICAL)  # the pool of each loop opens on first use
    gil = getattr(sys, "_is_gil_enabled", lambda: True)()
    print(f"Python {sys.version.split()[0]}, GIL {'on' if gil else 'off'}")
    for name, stage, times in STAGES:
        rates = [
            statistics.median(rate(stage, times, threads) for _ in range(ROUNDS))
            for threads in THREADS
        ]
        factors = " | ".join(
            f"{value:,.0f} ({value / rates[0]:.2f}x)" if index else f"{value:,.0f}"
            for index, value in enumerate(rates)
        )
        print(f"| {name} | {factors} |", flush=True)


if __name__ == "__main__":
    main()

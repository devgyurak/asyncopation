"""In-process micro-benchmarks: Django core async ORM vs Asyncopation, per call.

    uv run python -m bench.micro [--iterations 1000] [--only aget,gather3]

Asyncopation cases are reported as skipped until the API exists.

``driver.*`` cases (see ``bench/driver_micro.py``) compare the PostgreSQL driver with the raw
psycopg_pool calls it wraps at 1/8/64 tasks and report client CPU per operation and the paired
ratio vs the baseline. On MySQL/MariaDB (``ASYNCOPATION_DB``) the ``mysqldriver.*`` cases of
``bench/driver_micro_mysql.py`` replace them (``MySQLDriver`` vs raw asyncmy pool calls).

``hooks.*`` cases (see ``bench/hooks_micro.py``) time the executors on a ``RecordingDriver`` with 0
and 1 observers: the ADR-0005 hook overhead without database noise.

``transaction.*`` cases time ``async_atomic`` on the live database (ADR-0011): an empty block,
a nested savepoint, ten ``on_commit`` hooks, and ``list20`` inside a block (compare with
``asyncopation.list20``: the pinned executor and its rollback gate).
``deletion.cascade_120.*`` cases (see ``bench/deletion_micro.py``) delete the seeded hub with 120
spokes and 3 rims through ``aq(qs).adelete()`` and through Django's ``delete()`` in a thread, each in
a block that is rolled back: paired interleaved rounds with wall and CPU time and the statement
count (ADR-0013).
``writes.*`` cases (see ``bench/write_micro.py``) save a new and a loaded book and bulk-create 1000 rows
through ``asave()`` / ``abulk_create()`` and through Django in a thread, each rolled back (ADR-0014).
``fetch_mode.*`` cases (see ``bench/fetch_mode_micro.py``) compare 1000-row ``alist()``
materialization in ``FETCH_RAISE_PEERS`` with Django's ``FETCH_RAISE`` (paired, interleaved rounds;
the ADR-0010 10% gate).
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import platform
import time
from collections.abc import Awaitable, Callable
from typing import Any

from bench import (
    deletion_micro,
    driver_micro,
    driver_micro_mysql,
    fetch_mode_micro,
    hooks_micro,
    write_micro,
)
from bench.db import BENCH_DB, ROOT, ensure_bench_db, refuse_proxy
from bench.stats import summarize

type Case = Callable[[], Awaitable[Any]]

KEYS = [(key,) for key in range(1000)]


def compile_cases(pg_version: int | None, settings_dict: dict[str, Any] | None) -> dict[str, Case]:
    """`compile_scope` enter/restore cost, and a scoped `as_sql()` against an unscoped one
    (`get_compiler(connection=wrapper)`, which skips the `connections[...]` lookup); and the filter of
    a relation load over 1000 keys with Django's `TupleIn` and with `KeyIn` (`key_filter1000`).

    PostgreSQL only: the cases are built with the PostgreSQL compile-only wrapper; other backends
    report skipped.
    """
    from harness.catalog.models import Book

    wrapper: Any = None
    if pg_version is not None and settings_dict is not None:
        from asyncopation.compile.postgresql import wrapper_for
        from asyncopation.compile.server_info import PostgreSQLServerInfo

        wrapper = wrapper_for("default", settings_dict, PostgreSQLServerInfo(pg_version))

    def prepare() -> Any:
        if wrapper is None:
            raise NotImplementedError("these cases use the PostgreSQL compile-only wrapper")
        return wrapper

    async def scope_enter_exit() -> Any:
        from asyncopation.compile.scope import compile_scope

        with compile_scope("default", prepare(), autocommit=True):
            return None

    async def scoped_as_sql() -> Any:
        from asyncopation.compile.scope import compile_scope

        with compile_scope("default", prepare(), autocommit=True):
            return Book.objects.filter(published=True).query.get_compiler(using="default").as_sql()

    async def unscoped_as_sql() -> Any:
        wrapper = prepare()
        return Book.objects.filter(published=True).query.get_compiler(connection=wrapper).as_sql()

    def key_filter(lookup: Any) -> Case:
        async def compile_the_filter() -> Any:
            from django.db.models.expressions import ColPairs  # ty: ignore[missing-module-member]

            from asyncopation.compile.scope import compile_scope
            from harness.catalog.models import Author

            columns = [Author._meta.pk]
            lhs = ColPairs(Author._meta.db_table, columns, columns, columns[0])
            with compile_scope("default", prepare(), autocommit=True):
                query = Author.objects.filter(lookup(lhs, KEYS)).query
                return query.get_compiler(using="default").as_sql()

        return compile_the_filter

    from django.db.models.fields.tuple_lookups import TupleIn  # ty: ignore[import-not-found]

    from asyncopation._django.lookups import KeyIn

    return {
        "core.key_filter1000": key_filter(TupleIn),
        "asyncopation.key_filter1000": key_filter(KeyIn),
        "asyncopation.compile_scope": scope_enter_exit,
        "asyncopation.as_sql_scoped": scoped_as_sql,
        "asyncopation.as_sql_unscoped": unscoped_as_sql,
    }


def _noop_hook() -> None:
    pass


def build_cases(
    pk: int, pg_version: int | None = None, settings_dict: dict[str, Any] | None = None
) -> dict[str, Case]:
    from asyncopation import AFETCH_ONE, Param, async_atomic, declare, on_commit
    from harness.catalog.models import Author, Book, Tag

    book_by_pk = declare(Book.objects.filter(pk=Param("pk")))
    books_after = declare(Book.objects.filter(pk__gt=Param("pk"))[:20])

    async def core_aget() -> Any:
        return await Book.objects.aget(pk=pk)

    async def core_gather3() -> Any:
        return await asyncio.gather(
            Author.objects.afirst(), Book.objects.acount(), Tag.objects.afirst()
        )

    async def core_list20() -> Any:
        return [b async for b in Book.objects.all()[:20]]

    async def aopt_aget() -> Any:
        return await Book.aobjects.aget(pk=pk)

    async def aopt_gather3() -> Any:
        return await asyncio.gather(
            Author.aobjects.afirst(),
            Book.aobjects.acount(),
            Tag.aobjects.afirst(),
        )

    async def aopt_list20() -> Any:
        return await Book.aobjects.all()[:20].alist()

    # The same two reads with a filter, declared once (ADR-0020) and built for every call.
    async def declared_aget() -> Any:
        return await book_by_pk.aget(pk=pk)

    async def declared_list20() -> Any:
        return await books_after.alist(pk=0)

    async def built_list20() -> Any:
        return await Book.aobjects.filter(pk__gt=0)[:20].alist()

    # The N+1 page of the site (#16): 20 books and their authors, as Django core prefetches them, as
    # one `afetch()` loads them for every peer, and as 20 single loads.
    async def core_books_with_authors() -> Any:
        books = [b async for b in Book.objects.prefetch_related("author")[:20]]
        return [b.author.name for b in books]

    async def aopt_books_with_authors() -> Any:
        books = await Book.aobjects.all()[:20].alist()
        await books[0].afetch("author")
        return [b.author.name for b in books]

    async def aopt_books_with_authors_one() -> Any:
        books = await Book.aobjects.all()[:20].alist()
        return [(await b.afetch("author", mode=AFETCH_ONE)).name for b in books]

    # `prefetch_related` (#17): 20 authors, their books and the books' tags in three statements.
    async def core_prefetch_nested() -> Any:
        authors = Author.objects.order_by("pk").prefetch_related("books__tags")[:20]
        return [author async for author in authors]

    async def aopt_prefetch_nested() -> Any:
        authors = Author.aobjects.order_by("pk").prefetch_related("books__tags")[:20]
        return await authors.alist()

    # ADR-0011: BEGIN / COMMIT on one pinned connection, a savepoint, ten hooks, and list20 on the
    # pinned executor (its rollback gate reads the transaction slot on every statement).
    async def tx_empty_block() -> Any:
        async with async_atomic():
            pass

    async def tx_nested_savepoint() -> Any:
        async with async_atomic(), async_atomic():
            pass

    async def tx_on_commit_x10() -> Any:
        async with async_atomic():
            for _ in range(10):
                await on_commit(_noop_hook)

    async def tx_list20_in_block() -> Any:
        async with async_atomic():
            return await Book.aobjects.all()[:20].alist()

    return {
        "core.aget": core_aget,
        "core.gather3": core_gather3,
        "core.list20": core_list20,
        "asyncopation.aget": aopt_aget,
        "asyncopation.gather3": aopt_gather3,
        "asyncopation.list20": aopt_list20,
        "asyncopation.declared_aget": declared_aget,
        "asyncopation.declared_list20": declared_list20,
        "asyncopation.filtered_list20": built_list20,
        "core.books_with_authors": core_books_with_authors,
        "asyncopation.books_with_authors": aopt_books_with_authors,
        "asyncopation.books_with_authors_one": aopt_books_with_authors_one,
        "core.prefetch_nested": core_prefetch_nested,
        "asyncopation.prefetch_nested": aopt_prefetch_nested,
        "transaction.empty_block": tx_empty_block,
        "transaction.nested_savepoint": tx_nested_savepoint,
        "transaction.on_commit_x10": tx_on_commit_x10,
        "transaction.list20_in_block": tx_list20_in_block,
        **write_micro.cases(pk),
        **compile_cases(pg_version, settings_dict),
    }


async def measure(case: Case, iterations: int, warmup: int) -> dict[str, Any]:
    try:
        for _ in range(warmup):
            await case()
    except (AttributeError, ImportError, NotImplementedError) as exc:
        return {"status": "skipped", "reason": f"{type(exc).__name__}: {exc}"}
    samples: list[float] = []
    for _ in range(iterations):
        start = time.perf_counter_ns()
        await case()
        samples.append((time.perf_counter_ns() - start) / 1000)
    return {"status": "ok", "iterations": iterations, **summarize(samples)}


async def main_async(
    pk: int,
    pg_version: int | None,
    settings_dict: dict[str, Any] | None,
    iterations: int,
    warmup: int,
    only: set[str],
    driver: tuple[Any, Any, Any] | None,
    driver_seconds: float,
    driver_rounds: int,
    hooks_calls: int = 2000,
    hooks_rounds: int = 15,
    fetch_mode_calls: int = 10,
    fetch_mode_rounds: int = 21,
    deletion_calls: int = 10,
    deletion_rounds: int = 21,
) -> dict[str, Any]:
    cases = build_cases(pk, pg_version, settings_dict)
    selected = {k: v for k, v in cases.items() if not only or k.split(".", 1)[1] in only}
    hooks = hooks_micro.selected(only)
    fetch_modes = fetch_mode_micro.selected(only)
    deletions = deletion_micro.selected(only)
    import asyncopation

    # Open the pools before timing: the `asyncopation.*` cases measure queries, not the first open.
    await asyncopation.setup()
    try:
        results = {name: await measure(case, iterations, warmup) for name, case in selected.items()}
        if hooks:
            results |= await hooks_micro.run(hooks, hooks_calls, hooks_rounds)
        if fetch_modes:
            results |= await fetch_mode_micro.run(fetch_modes, fetch_mode_calls, fetch_mode_rounds)
        if deletions:
            results |= await deletion_micro.run(deletions, deletion_calls, deletion_rounds)
    finally:
        await asyncopation.close()
    if driver is not None:
        module, instance, config = driver
        names = module.selected(only)
        results |= await module.run(instance, config, names, driver_seconds, driver_rounds)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--iterations", type=int, default=1000)
    parser.add_argument("--warmup", type=int, default=100)
    parser.add_argument(
        "--only",
        default="",
        help=(
            "comma separated case suffixes: aget,gather3,list20,declared_aget,declared_list20,filtered_list20,books_with_authors,books_with_authors_one,prefetch_nested,compile_scope,key_filter1000,as_sql_scoped,"
            "as_sql_unscoped,empty_block,nested_savepoint,on_commit_x10,list20_in_block, hooks cases "
            "such as pinned_fetch.s0, fetch-mode cases such as alist1000 (both modes) or "
            "alist1000.raise_peers, deletion cases such as cascade_120 (both) or cascade_120.core, "
            "write cases such as save_insert.asyncopation, "
            "or driver cases such as "
            "select1.driver.t8 (the baselines of a selected driver case are added automatically)"
        ),
    )
    parser.add_argument(
        "--driver-seconds", type=float, default=1.0, help="seconds per driver.* round"
    )
    parser.add_argument("--driver-rounds", type=int, default=7, help="interleaved driver.* rounds")
    parser.add_argument("--hooks-calls", type=int, default=2000, help="calls per hooks.* batch")
    parser.add_argument("--hooks-rounds", type=int, default=15, help="interleaved hooks.* rounds")
    parser.add_argument(
        "--fetch-mode-calls", type=int, default=10, help="calls per fetch_mode.* batch"
    )
    parser.add_argument(
        "--fetch-mode-rounds", type=int, default=21, help="interleaved fetch_mode.* rounds"
    )
    parser.add_argument("--deletion-calls", type=int, default=10, help="calls per deletion.* batch")
    parser.add_argument(
        "--deletion-rounds", type=int, default=21, help="interleaved deletion.* rounds"
    )
    parser.add_argument("--skip-seed", action="store_true")
    args = parser.parse_args()
    refuse_proxy()

    if not args.skip_seed:
        ensure_bench_db()
    os.environ["ASYNCOPATION_DB_NAME"] = BENCH_DB
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "harness.settings")
    import django

    django.setup()
    from harness.catalog.models import Book

    pk = Book.objects.order_by("pk").values_list("pk", flat=True)[0]  # sync, before the loop starts
    from django.db import connection

    pg_version = connection.pg_version if connection.vendor == "postgresql" else None  # sync probe
    only = {s for s in args.only.split(",") if s}
    known = {
        "aget",
        "gather3",
        "list20",
        "books_with_authors",
        "books_with_authors_one",
        "prefetch_nested",
        "compile_scope",
        "key_filter1000",
        "as_sql_scoped",
        "as_sql_unscoped",
        "empty_block",
        "nested_savepoint",
        "on_commit_x10",
        "list20_in_block",
    }
    unknown = sorted(
        only
        - known
        - driver_micro.known_suffixes()
        - driver_micro_mysql.known_suffixes()
        - hooks_micro.known_suffixes()
        - fetch_mode_micro.known_suffixes()
        - deletion_micro.known_suffixes()
        - write_micro.known_suffixes()
    )
    if unknown:
        parser.error(f"--only matches no case: {', '.join(unknown)}")
    driver = build_driver(only)  # before the loop starts: resolving time zones reads from disk
    results = asyncio.run(
        main_async(
            pk,
            pg_version,
            connection.settings_dict,
            args.iterations,
            args.warmup,
            only,
            driver,
            args.driver_seconds,
            args.driver_rounds,
            args.hooks_calls,
            args.hooks_rounds,
            args.fetch_mode_calls,
            args.fetch_mode_rounds,
            args.deletion_calls,
            args.deletion_rounds,
        )
    )
    payload = {
        "kind": "micro",
        "meta": {
            "timestamp": dt.datetime.now(dt.UTC).isoformat(),
            "backend": os.environ.get("ASYNCOPATION_DB", "postgresql"),
            "python": platform.python_version(),
            "machine": f"{platform.system()} {platform.machine()} cpus={os.cpu_count()}",
        },
        "results": [{"case": name, **data} for name, data in results.items()],
    }
    out = ROOT / "bench/results" / f"micro-{dt.datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps(payload, indent=2))
    print(render(payload))
    print(f"\nwritten: {out.relative_to(ROOT)}")


def build_driver(only: set[str]) -> tuple[Any, Any, Any] | None:
    """``(module, driver, config)`` for the driver cases of the selected backend, else ``None``.

    ``module`` is ``driver_micro`` (PostgreSQL) or ``driver_micro_mysql`` (MySQL, MariaDB);
    ``None`` when none of its cases is selected.
    """
    vendor = os.environ.get("ASYNCOPATION_DB", "postgresql")
    module = driver_micro if vendor == "postgresql" else driver_micro_mysql
    if not module.selected(only):
        return None
    from django.conf import settings

    options: dict[str, Any] = {"use_tz": settings.USE_TZ, "time_zone": settings.TIME_ZONE}
    if vendor == "postgresql":
        from asyncopation.drivers.postgresql import PostgresDriver
        from asyncopation.drivers.postgresql.settings import build_config

        config = build_config("default", settings.DATABASES["default"], **options)
        return module, PostgresDriver(config), config
    from asyncopation.drivers.mysql.driver import MySQLDriver
    from asyncopation.drivers.mysql.settings import build_config as build_mysql_config

    mysql_config = build_mysql_config("default", settings.DATABASES["default"], **options)
    return module, MySQLDriver(mysql_config), mysql_config


def render(payload: dict[str, Any]) -> str:
    lines = [
        "| case | status | p50 µs | p95 µs | p99 µs | ops/s | CPU µs/op | paired ratio (IQR) "
        "| driver-getconn µs | load | note |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in payload["results"]:
        if row["status"] != "ok":
            note = row.get("error") or row.get("reason", "")
            lines.append(
                f"| {row['case']} | {row['status']} | - | - | - | - | - | - | - | - | {note} |"
            )
            continue
        cpu = f"{row['cpu_us']:.1f}" if "cpu_us" in row else "-"
        ratios = [
            f"{row[key]['median']:.2f}x [{row[key]['q1']:.2f}-{row[key]['q3']:.2f}] vs {key[6:]}"
            for key in ("ratio_raw", "ratio_getconn", "ratio_driver", "ratio_core")
            if key in row
        ]
        d = row.get("diff_getconn_us") or row.get("diff_driver_us")
        suffix = " vs driver" if "diff_driver_us" in row else ""
        diff = f"{d['median']:+.2f} [{d['q1']:+.2f}..{d['q3']:+.2f}]{suffix}" if d else "-"
        load = (
            f"{row['load_avg_1m_min']:.0f}-{row['load_avg_1m']:.0f}"
            if "load_avg_1m" in row
            else "-"
        )
        lines.append(
            f"| {row['case']} | ok | {_us(row['p50_us'])} | {_us(row['p95_us'])} | {_us(row['p99_us'])} "
            f"| {row['ops_per_s']:.0f} | {cpu} | {'; '.join(ratios) or '-'} | {diff} | {load} "
            f"| {row.get('note', '')} |"
        )
    return "\n".join(lines)


def _us(value: float) -> str:
    """Microseconds, with two decimals below 10 µs (the in-process ``hooks.*`` cases)."""
    return f"{value:.2f}" if value < 10 else f"{value:.0f}"


if __name__ == "__main__":
    main()

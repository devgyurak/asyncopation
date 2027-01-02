"""Fetch-mode micro-benchmark: ``FETCH_RAISE_PEERS`` against Django's ``FETCH_RAISE`` (ADR-0010).

``FETCH_RAISE_PEERS`` makes Django's ``ModelIterable`` build one peers list per evaluation (a
weakref per instance). ADR-0010 Consequences: if ``alist()`` materialization of 1000 rows is more
than 10% slower with it than with ``FETCH_RAISE``, the decision is reopened.

Cases are named ``fetch_mode.<what>1000.<mode>``:

* ``alist1000`` - ``engine.evaluate.evaluate_list`` of a fresh 1000-row QuerySet (compile, execute,
  materialize). Both modes go through ``evaluate_list`` directly, because ``aq()`` clones a
  ``FETCH_RAISE`` QuerySet into ``FETCH_RAISE_PEERS``.
* ``materialize1000`` - ``engine.materialize.materialize`` alone over rows fetched once (no I/O):
  the weakref cost without the compile and database time, which would dilute a materialization
  slowdown in ``alist1000``.

Both are gated: the decision is reopened when either paired median is above 1.10x.

The 1000 rows are ``UNION ALL`` copies of the seeded books (ten of ``harness.seed.N_BOOKS`` = 100), so
the instances are plain ``Book`` rows built by ``ModelIterable``. Each round times a batch of calls
per case (interleaved, the order rotated every round); ``p50`` is the median of the per-round means.
The ``raise_peers`` rows carry the paired ratio (per round: peers mean / raise mean; median and
IQR over the rounds) and their gate verdict in the ``note`` column.
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Awaitable, Callable
from typing import Any

from bench.stats import percentile

type Op = Callable[[], Awaitable[Any]]

ROWS = 1000
GATE = 1.10
MODES = ("raise", "raise_peers")
WHAT = ("alist1000", "materialize1000")
CASES = tuple(f"{what}.{mode}" for what in WHAT for mode in MODES)


def known_suffixes() -> set[str]:
    return set(CASES) | set(WHAT)


def selected(only: set[str]) -> list[str]:
    """The ``fetch_mode.*`` case suffixes ``--only`` selects (all of them when ``--only`` is empty;
    ``--only alist1000`` selects both modes of that case)."""
    return [name for name in CASES if not only or name in only or name.split(".")[0] in only]


def _thousand_books(mode: Any) -> Any:
    from harness.catalog.models import Book
    from harness.seed import N_BOOKS

    copies_count, remainder = divmod(ROWS, N_BOOKS)
    if remainder:
        raise RuntimeError(f"{ROWS} rows are not a whole number of copies of {N_BOOKS} books")
    copies = [Book.objects.order_by() for _ in range(copies_count)]
    return copies[0].union(*copies[1:], all=True).fetch_mode(mode)  # ty: ignore[missing-attribute] - missing from django-types


def _modes() -> dict[str, Any]:
    from django.db.models import FETCH_RAISE  # ty: ignore[missing-module-member]

    from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS

    return {"raise": FETCH_RAISE, "raise_peers": FETCH_RAISE_PEERS}


async def _ops() -> dict[str, Op]:
    from asyncopation.connection import lifecycle
    from asyncopation.connection.executor import current_executor
    from asyncopation.engine.compiled import compile_query
    from asyncopation.engine.evaluate import evaluate_list
    from asyncopation.engine.execute import execute_multi
    from asyncopation.engine.materialize import materialize

    ops: dict[str, Op] = {}
    for name, mode in _modes().items():

        def alist(mode: Any = mode) -> Awaitable[Any]:
            return evaluate_list(_thousand_books(mode))

        queryset = _thousand_books(mode)
        alias = queryset.db
        await lifecycle.ensure_driver(alias)
        compiled = compile_query(
            queryset, lifecycle.compile_wrapper(alias), alias=alias, autocommit=True
        )
        rows = await execute_multi(compiled, current_executor(alias))

        async def materialized(mode: Any = mode, compiled: Any = compiled, rows: Any = rows) -> Any:
            return materialize(_thousand_books(mode), compiled, rows)

        ops[f"alist1000.{name}"] = alist
        ops[f"materialize1000.{name}"] = materialized
    return ops


async def _batch(op: Op, calls: int) -> float:
    """Mean microseconds per call over one batch."""
    start = time.perf_counter_ns()
    for _ in range(calls):
        await op()
    return (time.perf_counter_ns() - start) / calls / 1000


async def run(names: list[str], calls: int, rounds: int) -> dict[str, dict[str, Any]]:
    ops = await _ops()
    counts = {name: len(await ops[name]()) for name in names}  # warm-up, and the row count check
    wrong = {name: count for name, count in counts.items() if count != ROWS}
    if wrong:
        raise RuntimeError(f"expected {ROWS} rows per call (is the bench DB seeded?): {wrong}")
    samples: dict[str, list[float]] = {name: [] for name in names}
    for index in range(rounds):
        shift = index % max(1, len(names))
        for name in names[shift:] + names[:shift]:
            samples[name].append(await _batch(ops[name], calls))
    results: dict[str, dict[str, Any]] = {}
    for name, values in samples.items():
        median = statistics.median(values)
        results[f"fetch_mode.{name}"] = {
            "status": "ok",
            "iterations": calls * rounds,
            "mean_us": statistics.fmean(values),
            "p50_us": median,  # percentiles are over the per-round means, not single calls
            "p95_us": percentile(values, 95),
            "p99_us": percentile(values, 99),
            "ops_per_s": 1e6 / median,
            "note": "p95/p99 of round means",
        }
    for what in WHAT:
        raise_, peers = samples.get(f"{what}.raise"), samples.get(f"{what}.raise_peers")
        if not raise_ or not peers:
            continue
        ratios = [p / r for p, r in zip(peers, raise_, strict=True)]
        median = statistics.median(ratios)
        q1, _, q3 = statistics.quantiles(ratios, n=4) if len(ratios) > 1 else [median] * 3
        row = results[f"fetch_mode.{what}.raise_peers"]
        row["paired_ratio"] = {"median": median, "q1": q1, "q3": q3}
        verdict = "PASS" if median <= GATE else "FAIL"
        row["note"] = (
            f"paired ratio {median:.3f}x [{q1:.3f}-{q3:.3f}] vs raise; "
            f"gate <= {GATE:.2f}x: {verdict}"
        )
    return results

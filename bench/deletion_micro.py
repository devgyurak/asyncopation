"""Deletion micro-benchmark: ``aq(qs).adelete()`` against Django's ``delete()`` (ADR-0013).

Cases are named ``deletion.cascade_120.<impl>``: both delete the seeded hub ``hub-5`` (120 spokes,
3 rims: 124 rows; 10 statements, 12 with the block's BEGIN / ROLLBACK) inside a transaction that is rolled back, so the seed stays as it
is.

* ``core`` - Django's sync ``delete()`` in ``transaction.atomic()``, run in a thread
  (``sync_to_async``), as an async view would call it.
* ``asyncopation`` - ``aq(qs).adelete()`` in ``async_atomic()``, left with an exception.

Each round times a batch of calls per case, interleaved, the order rotated every round; ``p50`` is
the median of the per-round means. ``cpu_us`` is the process CPU time per call (``time.process_time``
covers every thread, so Django's worker thread counts). The ``asyncopation`` row carries the paired
ratio (per round: asyncopation mean / core mean; median and IQR) for wall and CPU time, and both rows
carry the statement count of one call (the BEGIN / ROLLBACK of the block excluded).
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Awaitable, Callable
from typing import Any

from bench.stats import percentile

type Op = Callable[[], Awaitable[Any]]

IMPLS = ("core", "asyncopation")
CASES = tuple(f"cascade_120.{impl}" for impl in IMPLS)
HUB = "hub-5"


class _RolledBack(Exception):
    """Leaves the benchmark's ``async_atomic`` block so that it rolls back."""


def known_suffixes() -> set[str]:
    return set(CASES) | {"cascade_120"}


def selected(only: set[str]) -> list[str]:
    """The ``deletion.*`` case suffixes ``--only`` selects (``cascade_120`` selects both)."""
    return [name for name in CASES if not only or name in only or name.split(".")[0] in only]


def _ops() -> dict[str, Op]:
    from asgiref.sync import sync_to_async
    from django.db import transaction

    from asyncopation import aq, async_atomic
    from harness.catalog.models import Hub

    def core_sync() -> Any:
        with transaction.atomic():
            result = Hub.objects.filter(name=HUB).delete()
            transaction.set_rollback(True)
        return result

    async def core() -> Any:
        return await sync_to_async(core_sync)()

    async def ours() -> Any:
        result = None
        try:
            async with async_atomic():
                result = await aq(Hub.objects.filter(name=HUB)).adelete()
                raise _RolledBack
        except _RolledBack:
            pass
        return result

    return {"cascade_120.core": core, "cascade_120.asyncopation": ours}


def _is_control(sql: str) -> bool:
    return sql.strip().upper().split(" ")[0] in {"BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT"}


async def _statements(name: str, op: Op) -> tuple[Any, int]:
    """One call's result and its statement count (transaction control excluded)."""
    if name.endswith(".core"):
        from asgiref.sync import sync_to_async
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def captured() -> tuple[Any, int]:
            from django.db import transaction

            from harness.catalog.models import Hub

            with CaptureQueriesContext(connection) as queries, transaction.atomic():
                result = Hub.objects.filter(name=HUB).delete()
                transaction.set_rollback(True)
            return result, sum(not _is_control(q["sql"]) for q in queries.captured_queries)

        return await sync_to_async(captured)()
    from asyncopation import observe

    started: list[Any] = []

    def record(event: Any) -> None:
        if event.name == "query_started" and event.kind == "query":
            started.append(event)

    with observe(record):
        result = await op()
    return result, len(started)


async def _batch(op: Op, calls: int) -> tuple[float, float]:
    """Mean wall and CPU microseconds per call over one batch."""
    cpu = time.process_time()
    start = time.perf_counter_ns()
    for _ in range(calls):
        await op()
    wall = (time.perf_counter_ns() - start) / calls / 1000
    return wall, (time.process_time() - cpu) / calls * 1e6


def _ratio(ours: list[float], base: list[float]) -> dict[str, float]:
    ratios = [o / b for o, b in zip(ours, base, strict=True)]
    median = statistics.median(ratios)
    q1, _, q3 = statistics.quantiles(ratios, n=4) if len(ratios) > 1 else [median] * 3
    return {"median": median, "q1": q1, "q3": q3}


async def run(names: list[str], calls: int, rounds: int) -> dict[str, dict[str, Any]]:
    ops = _ops()
    checks = {name: await _statements(name, ops[name]) for name in names}  # also the warm-up
    results_seen = {name: result for name, (result, _) in checks.items()}
    if len({repr(result) for result in results_seen.values()}) > 1:
        raise RuntimeError(f"the implementations deleted different rows: {results_seen}")
    walls: dict[str, list[float]] = {name: [] for name in names}
    cpus: dict[str, list[float]] = {name: [] for name in names}
    for index in range(rounds):
        shift = index % max(1, len(names))
        for name in names[shift:] + names[:shift]:
            wall, cpu = await _batch(ops[name], calls)
            walls[name].append(wall)
            cpus[name].append(cpu)
    results: dict[str, dict[str, Any]] = {}
    for name in names:
        median = statistics.median(walls[name])
        results[f"deletion.{name}"] = {
            "status": "ok",
            "iterations": calls * rounds,
            "mean_us": statistics.fmean(walls[name]),
            "p50_us": median,  # percentiles are over the per-round means, not single calls
            "p95_us": percentile(walls[name], 95),
            "p99_us": percentile(walls[name], 99),
            "ops_per_s": 1e6 / median,
            "cpu_us": statistics.median(cpus[name]),
            "statements": checks[name][1],
            "note": f"p95/p99 of round means; {checks[name][1]} statements",
        }
    core, ours = "cascade_120.core", "cascade_120.asyncopation"
    if core in walls and ours in walls:
        row = results[f"deletion.{ours}"]
        row["ratio_core"] = _ratio(walls[ours], walls[core])
        cpu = _ratio(cpus[ours], cpus[core])
        row["ratio_cpu"] = cpu
        row["note"] += f"; CPU {cpu['median']:.2f}x [{cpu['q1']:.2f}-{cpu['q3']:.2f}] vs core"
    return results

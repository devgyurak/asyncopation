"""Read operations over a QuerySet: ``get``, ``first``, ``last``, ``earliest``, ``latest``, ``count``,
``exists``, ``contains``, ``aggregate``, ``in_bulk`` and ``explain`` (ADR-0002, ADR-0007).

Each follows Django 6.1's ``QuerySet`` method of the same name; the I/O goes through
``evaluate_list`` (rows) or a sans-I/O core (``engine.cores``).
"""

# Ported from django/db/models/query.py::QuerySet.get, QuerySet.first, QuerySet.count, QuerySet.exists @ 6.1.3
# Changes: evaluation goes through evaluate_list / the aggregation cores; `connections[...].features`
# is read from the compile-only wrapper of the open alias (dq.supports_select_for_update_with_limit).

from __future__ import annotations

from typing import Any

from asyncopation._django import in_bulk, reads
from asyncopation._django import query as dq
from asyncopation._django.own_reads import own_read
from asyncopation.connection import lifecycle
from asyncopation.engine.cores import (
    aggregation_core,
    count_core,
    exists_core,
    explain_core,
    in_bulk_core,
)
from asyncopation.engine.evaluate import evaluate_list, resolve_alias
from asyncopation.engine.runner import run_core, run_scopeless_core

__all__ = [
    "evaluate_aggregate",
    "evaluate_contains",
    "evaluate_count",
    "evaluate_earliest",
    "evaluate_exists",
    "evaluate_explain",
    "evaluate_first",
    "evaluate_get",
    "evaluate_in_bulk",
    "evaluate_last",
    "evaluate_latest",
]


async def evaluate_get(queryset: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
    """``QuerySet.get(*args, **kwargs)``: the one matching object, or the Django errors."""
    clone = dq.get_clone(queryset, args, kwargs)
    # Resolved here only when the decision below needs it; evaluate_list resolves it once.
    alias: str | None = None
    supports_limit = None
    if dq.select_for_update(clone):
        # Django reads `connections[alias].features` here; the compile-only wrapper carries the same
        # features, once the alias is open. The router is asked once for the alias and the answer is
        # reused by evaluate_list, where Django asks twice: intentional (ADR-0006, Decision 2).
        alias = resolve_alias(clone)
        await lifecycle.ensure_driver(alias)
        supports_limit = dq.supports_select_for_update_with_limit(lifecycle.compile_wrapper(alias))
    limit = dq.get_limit(clone, supports_limit=supports_limit)
    rows = await evaluate_list(clone, alias=alias)
    return dq.get_result(queryset.model, rows, limit)


async def evaluate_first(queryset: Any) -> Any:
    """``QuerySet.first()``: the first object (by ``pk`` when unordered), or ``None``."""
    sliced = dq.first_queryset(queryset)[:1]
    rows = (
        sliced if isinstance(sliced, list) else await evaluate_list(sliced)
    )  # list: a result cache
    return rows[0] if rows else None


async def evaluate_count(queryset: Any) -> int:
    """``QuerySet.count()``: the length of the result cache, else ``COUNT(*)``."""
    cached = dq.cached_result(queryset)
    if cached is not None:
        return len(cached)
    alias = resolve_alias(queryset)
    return await run_core(count_core(queryset.query), alias)


async def evaluate_exists(queryset: Any) -> bool:
    """``QuerySet.exists()``: whether the result cache has rows, else a ``LIMIT 1`` query."""
    cached = dq.cached_result(queryset)
    if cached is not None:
        return bool(cached)
    alias = resolve_alias(queryset)
    return await run_core(exists_core(queryset.query), alias)


async def evaluate_last(queryset: Any) -> Any:
    """``QuerySet.last()``: the last object (by ``pk`` when unordered), or ``None``."""
    rows = await evaluate_list(reads.last_queryset(queryset)[:1])
    return rows[0] if rows else None


async def evaluate_earliest(queryset: Any, fields: tuple[Any, ...]) -> Any:
    """``QuerySet.earliest(*fields)``."""
    return await _the_one(reads.earliest_queryset(queryset, *fields), "aearliest()")


async def evaluate_latest(queryset: Any, fields: tuple[Any, ...]) -> Any:
    """``QuerySet.latest(*fields)``."""
    return await _the_one(reads.latest_queryset(queryset, *fields), "alatest()")


async def _the_one(queryset: Any, what: str) -> Any:
    """``queryset.get()``, which Django calls here: the declared version of the class when it has one."""
    if own_read(queryset, "get", what):
        return await queryset.aget()
    return await evaluate_get(queryset, (), {})


async def evaluate_contains(queryset: Any, obj: Any) -> bool:
    """``QuerySet.contains(obj)``: from the result cache when it is filled, else a ``LIMIT 1`` query."""
    answer = reads.contains_queryset(queryset, obj)
    if isinstance(answer, bool):
        return answer
    if own_read(answer, "exists", "acontains()"):
        return await answer.aexists()
    return await evaluate_exists(answer)


async def evaluate_aggregate(
    queryset: Any, args: tuple[Any, ...], kwargs: dict[str, Any]
) -> dict[str, Any]:
    """``QuerySet.aggregate(*args, **kwargs)``."""
    query, exprs = reads.aggregate_query(queryset, args, kwargs)
    return await run_core(aggregation_core(query, exprs), resolve_alias(queryset))


async def evaluate_in_bulk(queryset: Any, id_list: Any, field_name: str) -> dict[Any, Any]:
    """``QuerySet.in_bulk(id_list, field_name=field_name)``."""
    bulk = in_bulk.prepare(queryset, id_list, field_name=field_name)
    return {} if bulk is None else await run_scopeless_core(in_bulk_core(bulk))


async def evaluate_explain(queryset: Any, format: str | None, options: dict[str, Any]) -> str:
    """``QuerySet.explain(format=format, **options)``."""
    query = reads.explain_query(queryset.query, format, options)
    return "\n".join(await run_core(explain_core(query), resolve_alias(queryset)))

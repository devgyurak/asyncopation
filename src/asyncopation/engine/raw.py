"""Evaluate a ``RawQuerySet``: its statement on an executor, its rows as instances (ADR-0022)."""

from __future__ import annotations

from typing import Any

from asyncopation._django import query as dq
from asyncopation._django import raw
from asyncopation.connection import lifecycle
from asyncopation.connection.executor import current_executor
from asyncopation.engine.evaluate import prefetch_pending, require_alias

__all__ = ["evaluate_raw"]


async def evaluate_raw(queryset: Any) -> list[Any]:
    """The instances of ``queryset``; fills its result cache, as ``evaluate_list`` does and with the same
    rules for a filled cache, a concurrent call and a failed prefetch."""
    cached = dq.cached_result(queryset)
    if cached is not None:
        if dq.pending_prefetch(queryset):
            await prefetch_pending(queryset, cached)
        return list(cached)
    alias = require_alias(raw.raw_alias(queryset))
    await lifecycle.ensure_driver(alias)
    wrapper = lifecycle.compile_wrapper(alias)
    sql, params = raw.statement(queryset, wrapper)
    answer = await current_executor(alias).execute(sql, params)
    cached = dq.cached_result(queryset)
    if cached is not None:  # a concurrent call finished first: share its objects
        return list(cached)
    if answer.rows is None:
        raise TypeError("raw() needs a statement that returns rows, such as SELECT")
    if answer.columns is None:  # an interceptor's or a test driver's answer
        raise TypeError(
            "raw() needs the names of the columns: set ExecResult.columns beside its rows"
        )
    result = raw.instances(queryset, wrapper, alias, answer.columns, answer.rows)
    if dq.pending_prefetch(queryset):
        await prefetch_pending(queryset, result)
        cached = dq.cached_result(queryset)
        if cached is not None:
            return list(cached)
    dq.set_cached_result(queryset, result)
    return list(result)

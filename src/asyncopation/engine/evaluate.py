"""Evaluate a QuerySet through the pipeline: compile -> execute -> materialize (ADR-0002)."""

from __future__ import annotations

from typing import Any

from asyncopation._django import query as dq
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation.connection import lifecycle
from asyncopation.connection.executor import current_executor
from asyncopation.engine.compiled import compile_query
from asyncopation.engine.execute import execute_multi
from asyncopation.engine.materialize import materialize

__all__ = ["evaluate_list", "prefetch_pending", "require_alias", "resolve_alias"]


def resolve_alias(queryset: Any) -> str:
    """The database alias of ``queryset``; an unconfigured one raises as ``connections[alias]`` does."""
    return require_alias(queryset.db)


def require_alias(alias: str) -> str:
    """``alias``, or ``ConnectionDoesNotExist`` as ``connections[alias]`` raises when it is not
    configured."""
    if not lifecycle.is_configured_alias(alias):
        raise dq.ConnectionDoesNotExist(f"The connection '{alias}' doesn't exist.")
    return alias


async def evaluate_list(queryset: Any, *, alias: str | None = None) -> list[Any]:
    """The result list of ``queryset`` (``await alist()``); fills the QuerySet's result cache.

    ``alias`` is the one the caller already resolved (the routers run once per evaluation).
    A pre-filled result cache is returned without I/O (its ``prefetch_related`` lookups run first when
    they have not yet, as in ``QuerySet._fetch_all``). The rows are published in the result cache
    only once their lookups are loaded: a concurrent ``alist()`` never sees them half prefetched,
    and a failed or cancelled prefetch leaves the QuerySet unevaluated.
    """
    cached = dq.cached_result(queryset)
    if cached is not None:
        if dq.pending_prefetch(queryset):
            await prefetch_pending(queryset, cached)
        return list(cached)
    dq.iterable_kind(queryset)  # refuse unsupported iterables before any I/O
    # The routers run here, once (unless the caller did): compile and materialize reuse the alias.
    alias = alias or resolve_alias(queryset)
    # Opening first matters: the compile-only wrapper exists only once the alias's server info is
    # known. `pinned` is read right before compiling, after the last await that could change it.
    await lifecycle.ensure_driver(alias)
    executor = current_executor(alias)
    wrapper = lifecycle.compile_wrapper(alias)
    compiled = compile_query(queryset, wrapper, alias=alias, autocommit=not executor.pinned)
    rows = await execute_multi(compiled, executor)
    cached = dq.cached_result(queryset)
    if (
        cached is not None
    ):  # a concurrent alist() on this QuerySet finished first: share its objects
        return list(cached)
    result = materialize(queryset, compiled, rows)
    if dq.pending_prefetch(queryset):
        await prefetch_pending(queryset, result)
        cached = dq.cached_result(queryset)
        if cached is not None:
            return list(cached)
    dq.set_cached_result(queryset, result)
    return list(result)


async def prefetch_pending(queryset: Any, result: list[Any]) -> None:
    """``QuerySet._prefetch_related_objects`` for ``result``."""
    # The prefetch evaluates its own QuerySets through the runner, which imports this module.
    from asyncopation.engine.prefetch import prefetch_core
    from asyncopation.engine.runner import run_scopeless_core

    await run_scopeless_core(
        prefetch_core(result, *dq.pending_prefetch(queryset), mode=FETCH_RAISE_PEERS)
    )
    dq.set_prefetch_done(queryset)

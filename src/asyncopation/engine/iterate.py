"""``QuerySet.aiterator()``: a QuerySet read in chunks, never kept (ADR-0002 Decision 4).

The rows come from one stream of the current executor (a server-side cursor where the driver has
one) and are materialized chunk by chunk, so memory holds one chunk of instances. The stream holds
its connection until the generator ends or is closed (ADR-0001 Decision 7).
"""

# Ported from django/db/models/query.py::QuerySet.aiterator @ 6.1.3
# Changes: the rows are the chunks of an executor stream, materialized per chunk, instead of slices
# of a sync generator advanced through `sync_to_async`, so the peers of an instance are the instances
# of its chunk (Django keeps one peers list for the whole iteration, which grows by one weak
# reference per row). `DISABLE_SERVER_SIDE_CURSORS` is the driver's business. With `prefetch_related`
# lookups inside a transaction every row is fetched first: the lookups' queries need the connection
# the stream would hold.

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

from asyncopation._django import query as dq
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation.connection import lifecycle
from asyncopation.connection.executor import PinnedExecutor, current_executor
from asyncopation.engine.compiled import CompiledQuery, ResultKind, compile_query
from asyncopation.engine.evaluate import resolve_alias
from asyncopation.engine.execute import execute_multi, trimmed
from asyncopation.engine.materialize import materialize
from asyncopation.engine.prefetch import prefetch_core
from asyncopation.engine.runner import run_scopeless_core

__all__ = ["iterate"]


async def iterate(queryset: Any, chunk_size: int) -> AsyncGenerator[Any]:
    """The results of ``queryset``, read ``chunk_size`` rows at a time; the result cache is neither
    read nor filled. Each chunk's ``prefetch_related`` lookups run before its first object is
    yielded."""
    if chunk_size <= 0:
        raise ValueError("Chunk size must be strictly positive.")
    dq.iterable_kind(queryset)  # refuse unsupported iterables before any I/O
    alias = resolve_alias(queryset)
    await lifecycle.ensure_driver(alias)
    executor = current_executor(alias)
    wrapper = lifecycle.compile_wrapper(alias)
    compiled = compile_query(queryset, wrapper, alias=alias, autocommit=not executor.pinned)
    if compiled.kind is ResultKind.EMPTY:
        return
    lookups = dq.prefetch_lookups(queryset)
    if lookups and isinstance(executor, PinnedExecutor):
        rows = await execute_multi(compiled, executor)
        for start in range(0, len(rows), chunk_size):
            executor.check_owner()  # as a stream's read: no prefetch after the block ended
            chunk = rows[start : start + chunk_size]
            for obj in await _load(queryset, compiled, chunk, lookups):
                yield obj
        return
    async with executor.stream(compiled.sql, compiled.params, chunk_size) as chunks:
        async for chunk in chunks:
            for obj in await _load(queryset, compiled, trimmed(compiled, chunk), lookups):
                yield obj


async def _load(queryset: Any, compiled: CompiledQuery, rows: list[Any], lookups: Any) -> list[Any]:
    result = materialize(queryset, compiled, rows)
    if lookups:
        await run_scopeless_core(prefetch_core(result, *lookups, mode=FETCH_RAISE_PEERS))
    return result

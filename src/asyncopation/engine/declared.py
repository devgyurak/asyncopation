"""A declared query: compiled at its first evaluation, then only its values change (ADR-0020).

A :class:`Declared` holds one QuerySet in the form it is evaluated in and, for each alias, the last
compiled statement that can be used again. What cannot is compiled at every evaluation, exactly as
``evaluate_list`` compiles a QuerySet, with the values in the place of the ``Param``s.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any, NamedTuple

from asyncopation._django import params as dp
from asyncopation._django import query as dq
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation.compile.scope import compile_scope
from asyncopation.connection import lifecycle
from asyncopation.connection.executor import current_executor
from asyncopation.engine.compiled import CompiledQuery, ResultKind, compile_statement, names_of
from asyncopation.engine.evaluate import resolve_alias
from asyncopation.engine.execute import execute_multi
from asyncopation.engine.materialize import materialize
from asyncopation.engine.prefetch import prefetch_core
from asyncopation.engine.runner import run_scopeless_core

__all__ = ["Declared"]


class _Kept(NamedTuple):
    wrapper: Any
    compiled: CompiledQuery
    slots: tuple[dp.Slot, ...]


class Declared:
    """``queryset`` (never evaluated itself), and its compiled statements."""

    __slots__ = ("_kept", "queryset")

    def __init__(self, queryset: Any) -> None:
        self.queryset = queryset
        self._kept: dict[tuple[str, bool], _Kept] = {}

    async def evaluate(self, values: Mapping[str, Any]) -> list[Any]:
        """The rows for ``values``, as ``evaluate_list`` returns those of a QuerySet with them."""
        queryset = self.queryset
        alias = resolve_alias(queryset)  # the routers run for every evaluation
        await lifecycle.ensure_driver(alias)
        executor = current_executor(alias)
        compiled = self.compile(values, alias, autocommit=not executor.pinned)
        result = materialize(queryset, compiled, await execute_multi(compiled, executor))
        if lookups := dq.prefetch_lookups(queryset):
            await run_scopeless_core(prefetch_core(result, *lookups, mode=FETCH_RAISE_PEERS))
        return result

    def compile(self, values: Mapping[str, Any], alias: str, *, autocommit: bool) -> CompiledQuery:
        """The statement for ``values``. The server's features are in the wrapper and
        ``select_for_update()`` reads ``autocommit``: a statement is used again only for the same."""
        wrapper = lifecycle.compile_wrapper(alias)
        kept = self._kept.get((alias, autocommit))
        if kept is not None and kept.wrapper is wrapper:
            compiled = kept.compiled
            with compile_scope(alias, wrapper, autocommit=autocommit):
                bound = dp.bind(kept.slots, compiled.params, values, compiled.compiler, wrapper)
            if bound is not None:
                return replace(compiled, params=bound)
        return self._compile(values, alias, wrapper, autocommit=autocommit)

    def _compile(
        self, values: Mapping[str, Any], alias: str, wrapper: Any, *, autocommit: bool
    ) -> CompiledQuery:
        query = dq.compile_copy(self.queryset)
        # In the scope, because a field may read the connection while it prepares its value.
        with compile_scope(alias, wrapper, autocommit=autocommit):
            filled, missing = dp.fill(query, values)
        notes = dp.Notes()
        try:
            compiled = compile_statement(
                query,
                alias,
                wrapper,
                autocommit=autocommit,
                kind=ResultKind.MULTI,
                values_names=names_of(self.queryset, query),
                watch=notes.watch,
            )
            dp.check_joins(compiled.compiler.query, missing)
            sent, blank, slots = dp.slots_of(filled, compiled.params)
        finally:
            notes.end()
            dp.end_fill(filled)
        if slots is not None and notes.always_the_same:
            self._kept[alias, autocommit] = _Kept(wrapper, replace(compiled, params=blank), slots)
        return replace(compiled, params=sent)

"""The compile stage: a QuerySet becomes a frozen ``CompiledQuery`` (ADR-0002 Decision 2).

Pure and synchronous, no I/O. It runs inside ``compile_scope`` so Django's ``get_compiler`` and
``as_sql`` see the compile-only wrapper, and it calls ``as_sql()`` exactly once because that call
mutates compiler state (``select``, ``klass_info``, ``col_count``...); the compiler instance travels
with the ``CompiledQuery`` so the materializer reads that same state.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

from django.core.exceptions import EmptyResultSet

from asyncopation._django import query as dq
from asyncopation._django import returning
from asyncopation.compile.scope import compile_scope

__all__ = [
    "CompiledQuery",
    "ResultKind",
    "compile_query",
    "compile_returning",
    "compile_statement",
    "names_of",
]


_NAMED_KINDS = frozenset({dq.IterableKind.VALUES, dq.IterableKind.NAMED})


class ResultKind(Enum):
    """What the execute stage must do. ``ROWCOUNT`` is a write statement (``DeleteQuery`` /
    ``UpdateQuery``) answered by its row count (ADR-0002 Decision 2, amended for #22); ``RETURNING``
    an INSERT, or an UPDATE that returns rows (ADR-0014 Decision 5)."""

    MULTI = "multi"
    SINGLE = "single"
    ROWCOUNT = "rowcount"
    RETURNING = "returning"
    EMPTY = "empty"


@dataclass(frozen=True, slots=True)
class CompiledQuery:
    alias: str
    compiler: Any
    sql: str
    params: tuple[Any, ...]
    kind: ResultKind
    col_count: int
    has_extra_select: bool
    values_names: tuple[str, ...] = ()
    requested: ResultKind = ResultKind.MULTI
    """The shape asked for (an EMPTY ``kind`` keeps it: SINGLE yields ``None``, MULTI ``[]``)."""


def compile_returning(
    query: Any, alias: str, wrapper: Any, *, autocommit: bool, fields: tuple[Any, ...]
) -> CompiledQuery:
    """Compile the ``InsertQuery`` / ``UpdateQuery`` ``query`` to return ``fields`` (kept on the compiler,
    ``returning_fields``). The INSERT compiler calls ``field.pre_save()`` here, inside ``compile_scope``."""
    with compile_scope(alias, wrapper, autocommit=autocommit):
        compiler = query.get_compiler(using=alias)
        sql, params = returning.statement(compiler, fields)
    kind = ResultKind.RETURNING
    return CompiledQuery(alias, compiler, sql, tuple(params), kind, 0, False, (), kind)


def compile_query(queryset: Any, wrapper: Any, *, alias: str, autocommit: bool) -> CompiledQuery:
    """Compile ``queryset`` for MULTI evaluation on ``alias`` (see :func:`compile_statement`).

    ``alias`` is the one the caller resolved (``queryset.db`` runs the database routers, so it is
    read once per evaluation and passed on, as Django's iterables do).
    """
    query = dq.compile_copy(queryset)
    # Compiled on a copy: as_sql() mutates its Query and two evaluations of one QuerySet may overlap.
    # Names are read before as_sql(): compiling a combined query adds `__orderbycol<N>` annotations
    # (ADR-0002).
    names = names_of(queryset, query)
    return compile_statement(
        query, alias, wrapper, autocommit=autocommit, kind=ResultKind.MULTI, values_names=names
    )


def names_of(queryset: Any, query: Any) -> tuple[str, ...]:
    """The key names of the rows of ``queryset``, read from its copy ``query`` before it is compiled."""
    return tuple(dq.values_names(query)) if dq.iterable_kind(queryset) in _NAMED_KINDS else ()


def compile_statement(
    query: Any,
    alias: str,
    wrapper: Any,
    *,
    autocommit: bool,
    kind: ResultKind,
    elide_empty: bool = True,
    values_names: tuple[str, ...] = (),
    watch: Callable[[Any], object] | None = None,
) -> CompiledQuery:
    """Compile ``query`` (a Django ``Query``) for ``alias``; ``kind`` is MULTI, SINGLE or ROWCOUNT.

    ``EmptyResultSet`` or empty SQL gives ``ResultKind.EMPTY``: nothing is executed (Django's
    ``execute_sql`` returns an empty iterator, or ``None`` for SINGLE and ROW_COUNT). ``autocommit``
    is ``not executor.pinned``; ``elide_empty`` is what ``get_compiler`` takes (aggregations). A
    ROWCOUNT statement (a ``DeleteQuery`` or ``UpdateQuery``) does not read ``col_count`` /
    ``has_extra_select``: the write compilers do not reliably set them (ADR-0013 Decision 7).
    ``watch`` gets the compiler before ``as_sql()`` (a declared query, ADR-0020).
    """
    with compile_scope(alias, wrapper, autocommit=autocommit):
        compiler = query.get_compiler(using=alias, elide_empty=elide_empty)
        if watch is not None:
            watch(compiler)
        try:
            sql, params = compiler.as_sql()
            if not sql:
                raise EmptyResultSet
        except EmptyResultSet:
            return CompiledQuery(
                alias, compiler, "", (), ResultKind.EMPTY, 0, False, values_names, kind
            )
        if kind is ResultKind.ROWCOUNT:
            return CompiledQuery(alias, compiler, sql, tuple(params), kind, 0, False, (), kind)
        return CompiledQuery(
            alias,
            compiler,
            sql,
            tuple(params),
            kind,
            dq.col_count(compiler),
            dq.has_extra_select(compiler),
            values_names,
            kind,
        )

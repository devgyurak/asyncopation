"""Sans-I/O cores of the write statements (ADR-0013 Decisions 7 and 8).

``raw_delete_core`` is ``QuerySet._raw_delete``, ``delete_batch_core`` is
``DeleteQuery.delete_batch``, ``update_core`` is ``SQLUpdateCompiler.execute_sql(ROW_COUNT)`` with
its ``pre_sql_setup``, ``update_batch_core`` is ``UpdateQuery.update_batch`` and
``update_queryset_core`` is the execution part of ``QuerySet.update``. Their Django-side halves are
in ``asyncopation._django.deletion`` and ``asyncopation._django.update``. They yield ``Compile`` /
``Execute`` (``ROWCOUNT`` for the writes, ``MULTI`` for the pk ``SELECT`` of an update) and
``MarkForRollbackOnError``, so they are driven by ``run_core`` on the statement's alias. The
deletion cores of #22 use them; #21's ``aupdate()`` reuses the update cores.
"""

# Ported from django/db/models/sql/compiler.py::SQLUpdateCompiler.execute_sql @ 6.1.3
# Ported from django/db/models/sql/subqueries.py::DeleteQuery.delete_batch, UpdateQuery.update_batch @ 6.1.3
# Ported from django/db/models/query.py::QuerySet.update, QuerySet._raw_delete @ 6.1.3
# Changes: each `execute_sql` is a `Compile` + `Execute` request (`ROWCOUNT`; `MULTI` for the pk
# SELECT of `pre_sql_setup`), `mark_for_rollback_on_error` a `MarkForRollbackOnError` request;
# `update_batch` uses ROWCOUNT and discards the count (Django: `NO_RESULTS`); the query building is
# in `_django/update.py` and `_django/deletion.py`.

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from asyncopation._django import deletion as ddel
from asyncopation._django import query as dq
from asyncopation._django import returning as dret
from asyncopation._django import update as dupdate
from asyncopation.compile.wrapper import CompileOnlyMixin
from asyncopation.engine.compiled import ResultKind
from asyncopation.engine.runner import Compile, Core, Execute, MarkForRollbackOnError, Returning

__all__ = [
    "delete_batch_core",
    "insert_core",
    "raw_delete_core",
    "update_batch_core",
    "update_core",
    "update_queryset_core",
    "update_returning_core",
]


def raw_delete_core(queryset: Any) -> Core[int | None]:
    """``queryset._raw_delete(using)``: one DELETE of the QuerySet's rows, no signals, no cascade;
    its row count, ``None`` when the query is empty (``EmptyResultSet``), as in Django."""
    compiled = yield Compile(ddel.raw_delete_query(queryset), ResultKind.ROWCOUNT)
    count = yield Execute(compiled)
    return count


def delete_batch_core(model: Any, pk_list: Sequence[Any]) -> Core[int]:
    """``sql.DeleteQuery(model).delete_batch(pk_list, using)``: one DELETE per
    ``GET_ITERATOR_CHUNK_SIZE`` pks, the row counts summed (0 for no pks, without a statement)."""
    query = ddel.delete_query(model)
    # number of objects deleted
    num_deleted = 0
    for chunk in dq.chunks(pk_list):
        ddel.filter_delete_chunk(query, chunk)
        compiled = yield Compile(query, ResultKind.ROWCOUNT)
        num_deleted += yield Execute(compiled)
    return num_deleted


def update_core(query: Any, using: str) -> Core[int]:
    """``query.get_compiler(using).execute_sql(ROW_COUNT)`` for an ``UpdateQuery``, driven by
    ``run_core`` on ``using`` (another alias raises ``RuntimeError`` before any request).

    The pk ``SELECT`` of ``pre_sql_setup`` is yielded only when it does I/O (related updates, or
    several tables without ``update_can_self_select``); then the UPDATE (compiled from a copy on
    which ``pre_sql_setup`` does nothing more) and each ancestor update. Returns the row count of
    the first non-empty statement, as Django (never ``None``). ``query`` is not mutated.
    """
    probe, pre = dupdate.pre_select(query, using, _require_compile_scope)
    if pre is None:
        statement, related = probe, []
    else:
        compiled = yield Compile(pre.query, ResultKind.MULTI)
        rows = yield Execute(compiled)
        statement, related = dupdate.prepared_update(query, pre, rows)
    compiled = yield Compile(statement, ResultKind.ROWCOUNT)
    row_count = yield Execute(compiled)
    is_empty = row_count is None
    row_count = row_count or 0

    for related_query in related:
        aux_row_count = yield from update_core(related_query, using)
        if is_empty and aux_row_count:
            # Returns the row count for any related updates as the number
            # of rows updated.
            row_count = aux_row_count
            is_empty = False
    return row_count


def _require_compile_scope(connection: Any) -> None:
    """Refuse a ``using`` that is not the alias of the compile scope the core runs in:
    ``connections[using]`` would be Django's real wrapper (whose MySQL features may query the
    server), not the compile-only one."""
    if isinstance(connection, CompileOnlyMixin):
        return
    raise RuntimeError(
        f"an update core given using={connection.alias!r} must be driven by run_core() on "
        "that alias (its compile scope)"
    )


def update_batch_core(
    model: Any, pk_list: Sequence[Any], values: dict[str, Any], using: str
) -> Core[None]:
    """``sql.UpdateQuery(model).update_batch(pk_list, values, using)``: one ``update_core`` run per
    ``GET_ITERATOR_CHUNK_SIZE`` pks (the count is discarded)."""
    query = dupdate.batch_query(model, values)
    for chunk in dq.chunks(pk_list):
        dupdate.filter_chunk(query, chunk)
        yield from update_core(query, using)


def update_queryset_core(queryset: Any, values: dict[str, Any], using: str) -> Core[int]:
    """``queryset.update(**values)`` on ``using``: the update query as Django builds it, run inside
    ``MarkForRollbackOnError``; the result cache is reset. ``using`` is
    ``_django.update.update_alias(queryset)`` (the write router, read outside ``compile_scope``)
    and the core is driven by ``run_core`` on it."""
    query = dupdate.update_query(queryset, values)
    rows = yield MarkForRollbackOnError(update_core(query, using))
    dupdate.clear_result_cache(queryset)
    return rows


def insert_core(query: Any, returning_fields: Sequence[Any]) -> Core[list[Any]]:
    """``query.get_compiler(using).execute_sql(returning_fields)`` for an ``InsertQuery``: the rows of the
    returned fields, ``[]`` when the backend cannot return them."""
    return (yield Returning(query, tuple(returning_fields)))


def update_returning_core(
    query: Any, using: str, returning_fields: Sequence[Any]
) -> Core[list[Any]]:
    """``query.get_compiler(using).execute_returning_sql(returning_fields)`` for an ``UpdateQuery``: one
    row per updated row, empty ones when nothing is returned."""
    if dret.returns_updated_rows(query, using, returning_fields):
        return (yield Returning(query, tuple(returning_fields)))
    count = yield from update_core(query, using)
    return [()] * count

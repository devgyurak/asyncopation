"""The write statements that answer rows, split at their I/O (ADR-0014 Decision 5).

``SQLInsertCompiler.execute_sql(returning_fields)`` (every INSERT: the fields may be empty) and
``SQLUpdateCompiler.execute_returning_sql(returning_fields)``: :func:`statement` is what they execute,
:func:`returned_rows` turns its outcome into the rows they return. The runner's
``Returning`` request does the I/O between them. No awaits and no I/O.
"""

# Ported from django/db/models/sql/compiler.py::SQLInsertCompiler.execute_sql, SQLUpdateCompiler.execute_returning_sql @ 6.1.3
# Changes: split around `cursor.execute()`, which runs once (our backends have `has_bulk_insert`); `fetch_returned_rows(cursor, ...)` and `last_insert_id(cursor,
# ...)` are the driver's `ExecResult.rows` and `lastrowid`; the row-count branch of
# `execute_returning_sql` is the caller's (`engine.write.update_returning_core`), which asks
# `returns_updated_rows` first.

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from django.db.models import AutoField
from django.db.models.sql.subqueries import InsertQuery

__all__ = ["returned_rows", "returns_updated_rows", "statement"]


def statement(compiler: Any, returning_fields: Sequence[Any]) -> tuple[str, tuple[Any, ...]]:
    """The ``(sql, params)`` of an INSERT or UPDATE ``compiler`` that returns ``returning_fields``."""
    query = compiler.query
    compiler.returning_fields = list(returning_fields) or None
    if not isinstance(query, InsertQuery):
        return compiler.as_sql()
    features = compiler.connection.features
    assert not (
        returning_fields and len(query.objs) != 1 and not features.can_return_rows_from_bulk_insert
    )
    # One statement per object only on a backend without `has_bulk_insert`: none of ours.
    ((sql, params),) = compiler.as_sql()
    return sql, params


def returned_rows(
    compiler: Any, rows: list[tuple[Any, ...]] | None, lastrowid: int | None
) -> list[Any]:
    """The converted rows of ``compiler``'s returning fields, from the outcome of its statement."""
    returning_fields = compiler.returning_fields
    if not returning_fields:
        return []
    query = compiler.query
    features = compiler.connection.features
    table = query.get_meta().db_table
    fetched: Any = rows
    cols = [field.get_col(table) for field in returning_fields]
    if isinstance(query, InsertQuery):
        obj_len = len(query.objs)
        if not (
            (features.can_return_rows_from_bulk_insert and obj_len > 1)
            or (features.can_return_columns_from_insert and obj_len == 1)
        ):
            if not isinstance(returning_fields[0], AutoField):
                # Backend doesn't support returning fields and no auto-field that can be retrieved
                # from `last_insert_id` was specified.
                return []
            fetched, cols = [(lastrowid,)], cols[:1]
    converters = compiler.get_converters(cols)
    if converters:
        fetched = compiler.apply_converters(fetched, converters)
    return list(fetched)


def returns_updated_rows(query: Any, using: str, returning_fields: Sequence[Any]) -> bool:
    """Whether ``execute_returning_sql`` runs ``UPDATE ... RETURNING`` for ``query`` (else it answers one
    empty row per updated row). Runs inside ``compile_scope`` of ``using``."""
    if query.get_related_updates():
        raise NotImplementedError(
            "Update returning is not implemented for queries with related updates."
        )
    features = query.get_compiler(using).connection.features
    return bool(returning_fields) and features.can_return_rows_from_update

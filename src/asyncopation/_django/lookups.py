"""The key filter of a forward relation load, without an expression per key (#117).

Django filters the related rows with a ``TupleIn`` whose right side becomes one ``Tuple`` and one
``Value`` expression per key, each compiled on its own: most of the CPU time of a large load. For a
key of one column the SQL is ``((%s), (%s), ...)``, with ``(NULL)`` for a key prepared to None, so it is
written directly here.

Oracle takes at most 1000 keys in one list. Django splits a longer one for a filter of one plain column only and passes the
keys of a ``TupleIn`` on as they are, which the driver refuses. Here such a filter becomes several lists joined with ``OR``
(ADR-0024 Decision 11).
"""

# Ported from django/db/models/fields/tuple_lookups.py::TupleIn.process_rhs @ 6.1.3
# Ported from django/db/models/expressions.py::Value.as_sql, Func.as_sql @ 6.1.3
# Changes: for one column, the text that `Tuple` (a `Func`) and `Value` compile to is written directly,
# with the parameters `Value.as_sql` prepares and its `NULL` for a key prepared to None. Everything
# else goes to Django's method: a composite key, a subquery, a key that is an expression, a field with
# its own placeholder or that raises EmptyResultSet or FullResultSet for a key, no key at all.
# `as_sql` is ours: `In.as_sql` splits a list that is too long into `rhs_params`, which are whole keys here.

from __future__ import annotations

from typing import Any

from django.core.exceptions import EmptyResultSet, FullResultSet
from django.db.models.fields.tuple_lookups import TupleIn  # ty: ignore[import-not-found] - missing from django-types

__all__ = ["KeyIn"]


class KeyIn(TupleIn):
    """``TupleIn`` with the same SQL and parameters, compiled faster for a key of one column, and in several lists where one
    would be too long for the database."""

    def as_sql(self, compiler: Any, connection: Any) -> Any:
        size = connection.ops.max_in_list_size()
        if (
            not size
            or not self.rhs_is_direct_value()
            or len(self.rhs) <= size
            or not connection.features.supports_tuple_lookups  # Django writes no list then
        ):
            return super().as_sql(compiler, connection)
        lists: list[str] = []
        params: list[Any] = []
        for start in range(0, len(self.rhs), size):
            try:
                sql, sql_params = KeyIn(self.lhs, self.rhs[start : start + size]).as_sql(
                    compiler, connection
                )
            except EmptyResultSet:  # NULL keys only
                continue
            lists.append(sql)
            params.extend(sql_params)
        if not lists:
            raise EmptyResultSet
        return f"({' OR '.join(lists)})", tuple(params)

    def process_rhs(self, compiler: Any, connection: Any) -> Any:
        if len(self.lhs) != 1 or not self.rhs_is_direct_value():
            return super().process_rhs(compiler, connection)
        (column,) = self.lhs
        field = column.output_field
        # NULL is equal to nothing: Django leaves such a key out too.
        keys = [key for (key,) in self.rhs if key is not None]
        if (
            not keys  # Django's method raises EmptyResultSet
            or hasattr(field, "get_placeholder_sql")
            or any(hasattr(key, "as_sql") for key in keys)
        ):
            return super().process_rhs(compiler, connection)
        try:
            prepared = [field.get_db_prep_value(key, connection=connection) for key in keys]
        except (EmptyResultSet, FullResultSet):  # `Func.as_sql` replaces what a key raised
            return super().process_rhs(compiler, connection)
        placeholders = ", ".join(["(NULL)" if value is None else "(%s)" for value in prepared])
        return f"({placeholders})", tuple(value for value in prepared if value is not None)

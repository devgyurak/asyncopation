"""The key filter of a forward relation load, without an expression per key (#117).

Django filters the related rows with a ``TupleIn`` whose right side becomes one ``Tuple`` and one
``Value`` expression per key, each compiled on its own: most of the CPU time of a large load. For a
key of one column the SQL is always ``((%s), (%s), ...)``, so it is written directly here.
"""

# Ported from django/db/models/fields/tuple_lookups.py::TupleLookupMixin.process_rhs @ 6.1.3
# Changes: for one column, the text `Tuple.as_sql` and `Value.as_sql` produce is written directly, with
# the parameters `Value.as_sql` prepares. Everything else goes to Django's method: a composite key, a
# subquery, a key that is an expression, a field with its own placeholder, a key prepared to None.

from __future__ import annotations

from typing import Any

from django.db.models.fields.tuple_lookups import TupleIn  # ty: ignore[import-not-found] - missing from django-types

__all__ = ["KeyIn"]


class KeyIn(TupleIn):
    """``TupleIn`` with the same SQL and parameters, compiled faster for a key of one column."""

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
        params = [field.get_db_prep_value(key, connection=connection) for key in keys]
        if None in params:
            return super().process_rhs(compiler, connection)
        return f"({', '.join(['(%s)'] * len(params))})", params

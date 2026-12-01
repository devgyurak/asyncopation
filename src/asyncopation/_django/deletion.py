"""The pure halves of Django's DELETE statements (ADR-0013 Decisions 3 and 8).

``QuerySet._raw_delete`` and ``DeleteQuery.delete_batch`` / ``do_query`` build ``DeleteQuery``
objects and run ``execute_sql(ROW_COUNT)``; the generators in ``engine/write.py`` yield those
statements as requests, and this module builds the queries. No request, no ``await``. The
``Collector``'s pure half joins it with #22's collect and delete cores.
"""

# Ported from django/db/models/query.py::QuerySet._raw_delete @ 6.1.3
# Ported from django/db/models/sql/subqueries.py::DeleteQuery.delete_batch, DeleteQuery.do_query @ 6.1.3
# Changes: `execute_sql(ROW_COUNT)` is the core's `Compile` + `Execute`; `delete_batch`'s chunk loop
# and the sum of the row counts live in the core (`engine/write.py`).

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from django.db.models.sql.subqueries import DeleteQuery

__all__ = ["delete_query", "filter_delete_chunk", "raw_delete_query"]


def raw_delete_query(queryset: Any) -> Any:
    """The ``DeleteQuery`` that ``queryset._raw_delete(using)`` executes."""
    query = queryset.query.clone()
    query.__class__ = DeleteQuery
    return query


def delete_query(model: Any) -> Any:
    """``sql.DeleteQuery(model)``, the query ``Collector.delete`` runs ``delete_batch`` on."""
    return DeleteQuery(model)


def filter_delete_chunk(query: Any, chunk: Sequence[Any]) -> None:
    """One chunk of ``delete_batch`` up to ``do_query``'s ``execute_sql``: ``WHERE <pk attname> IN
    chunk`` on the model's table alone."""
    self = query
    field = self.get_meta().pk
    self.clear_where()
    self.add_filter(f"{field.attname}__in", chunk)
    # do_query(self.get_meta().db_table, self.where, using)
    table = self.get_meta().db_table
    where = self.where
    self.alias_map = {table: self.alias_map[table]}
    self.where = where

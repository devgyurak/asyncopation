"""The parts of ``QuerySet``'s remaining read methods that run no query: ``last``, ``earliest``,
``latest``, ``contains``, ``aggregate`` and ``explain`` up to, or after, their evaluation. The
evaluations are in ``asyncopation.engine.read``. No awaits and no I/O.
"""

# Ported from django/db/models/query.py::QuerySet.last, QuerySet._earliest, QuerySet.earliest, QuerySet.latest, QuerySet.contains, QuerySet.aggregate @ 6.1.3
# Changes: each stops before its evaluation. `last_queryset` returns the QuerySet `last()` slices,
# `earliest_queryset` / `latest_queryset` the one `_earliest()` calls `get()` on, `contains_queryset`
# the one `contains()` calls `exists()` on, or the answer when it needs no query, and
# `aggregate_query` the query and expressions `aggregate()` passes to `get_aggregation()`. The
# `TypeError`s raised in an `except` clause suppress its context (`from None`).
# Ported from django/db/models/sql/query.py::Query.explain @ 6.1.3
# Changes: returns the clone with its `explain_info` instead of running the compiler.
# Ported from django/db/models/sql/compiler.py::SQLCompiler.explain_query @ 6.1.3
# Changes: takes the rows, not the chunks of rows `execute_sql()` returns, and the format; returns
# the list of lines. A row is always a tuple, so the `str` case is gone.

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from django.db.models.sql.query import (
    EXPLAIN_OPTIONS_PATTERN,  # ty: ignore[missing-module-member] - missing from django-types
    ExplainInfo,  # ty: ignore[missing-module-member] - missing from django-types
)

from asyncopation._django import query as dq
from asyncopation._django.release import AFTER_6_1

__all__ = [
    "aggregate_query",
    "contains_queryset",
    "earliest_queryset",
    "explain_lines",
    "explain_query",
    "last_queryset",
    "latest_queryset",
]


def last_queryset(queryset: Any) -> Any:
    """The QuerySet ``QuerySet.last`` slices: reversed, by ``-pk`` when it has no ordering."""
    if queryset.ordered or not queryset.query.default_ordering:
        clone = queryset.reverse()
    else:
        queryset._check_ordering_first_last_queryset_aggregation(method="last")
        clone = queryset.order_by("-pk")
    return dq.raise_on_fetch(dq.own_clone(clone, queryset))


def _earliest(self: Any, *fields: Any) -> Any:
    if fields:
        order_by = fields
    else:
        order_by = self.model._meta.get_latest_by
        if order_by and not isinstance(order_by, (tuple, list)):
            order_by = (order_by,)
    if order_by is None:
        raise ValueError(
            "earliest() and latest() require either fields as positional "
            "arguments or 'get_latest_by' in the model's Meta."
        )
    obj = self._chain()
    obj.query.set_limits(high=1)
    obj.query.clear_ordering(force=True)
    obj.query.add_ordering(*order_by)
    return obj


def earliest_queryset(queryset: Any, *fields: Any) -> Any:
    if queryset.query.is_sliced:
        raise TypeError("Cannot change a query once a slice has been taken.")
    return _earliest(queryset, *fields)


def latest_queryset(queryset: Any, *fields: Any) -> Any:
    if queryset.query.is_sliced:
        raise TypeError("Cannot change a query once a slice has been taken.")
    return _earliest(queryset.reverse(), *fields)


def contains_queryset(self: Any, obj: Any) -> Any:
    """The QuerySet whose ``exists()`` answers ``contains(obj)``, or a bool when no query is needed."""
    self._not_support_combined_queries("contains")
    if self._fields is not None:
        raise TypeError("Cannot call QuerySet.contains() after .values() or .values_list().")
    try:
        if obj._meta.concrete_model != self.model._meta.concrete_model:
            return False
    except AttributeError:
        raise TypeError("'obj' must be a model instance.") from None
    if not obj._is_pk_set():
        what = "objects without a primary key" if AFTER_6_1 else "unsaved objects"
        raise ValueError(f"QuerySet.contains() cannot be used on {what}.")
    if self._result_cache is not None:
        return obj in self._result_cache
    return self.filter(pk=obj.pk)


def aggregate_query(
    self: Any, args: tuple[Any, ...], kwargs: dict[str, Any]
) -> tuple[Any, dict[str, Any]]:
    """What ``aggregate(*args, **kwargs)`` passes on: a chained query and the named expressions."""
    if self.query.distinct_fields:
        raise NotImplementedError("aggregate() + distinct(fields) not implemented.")
    self._validate_values_are_expressions((*args, *kwargs.values()), method_name="aggregate")
    for arg in args:
        # The default_alias property raises TypeError if default_alias can't be set automatically
        # or AttributeError if it isn't an attribute.
        try:
            arg.default_alias  # noqa: B018 - read for its error
        except (AttributeError, TypeError):
            raise TypeError("Complex aggregates require an alias") from None
        kwargs[arg.default_alias] = arg
    return self.query.chain(), kwargs


def explain_query(query: Any, format: str | None, options: dict[str, Any]) -> Any:
    """A clone of ``query`` that compiles to its EXPLAIN."""
    q = dq.clone_query(query)
    for option_name in options:
        if not EXPLAIN_OPTIONS_PATTERN.fullmatch(option_name) or "--" in option_name:
            raise ValueError(f"Invalid option name: {option_name!r}.")
    q.explain_info = ExplainInfo(format, options)
    return q


def explain_lines(rows: Iterable[tuple[Any, ...]], format_: str | None) -> list[str]:
    # Some backends return 1 item tuples with strings, and others return tuples with integers and
    # strings. Flatten them out into strings.
    output_formatter = json.dumps if format_ and format_.lower() == "json" else str
    return [" ".join([output_formatter(column) for column in row]) for row in rows]

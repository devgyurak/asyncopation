"""``RawQuerySet`` around its query (ADR-0022): the statement with its adapted parameters, and the instances
of its rows. No awaits and no I/O; Django's own ``RawQuery`` never runs.
"""

# Ported from django/db/models/query.py::RawModelIterable.__iter__, RawQuerySet.resolve_model_init_order, RawQuerySet.columns, RawQuerySet.model_fields @ 6.1.3
# Ported from django/db/models/sql/query.py::RawQuery._execute_query, RawQuery.get_columns @ 6.1.3
# Changes: the connection is the compile-only wrapper of the alias the RawQuery holds; the column names and
# the rows are what the driver answered; the generator is a list builder. As for every QuerySet, the
# instances of a plain model are built without `Model.__init__` (ADR-0017), and those of a `from_db()` override get
# the fetch mode, a None that it returns not being added to the peers (ADR-0006 Decision 4).

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from weakref import ref as weak_ref

from django.core.exceptions import FieldDoesNotExist
from django.db.models.query import RawQuerySet
from django.db.models.sql.query import RawQuery

from asyncopation._django import query as dq
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS

__all__ = ["RawQuerySet", "instances", "raising", "raw_alias", "statement"]


def raising(queryset: Any) -> Any:
    """A clone of ``queryset`` in ``FETCH_RAISE_PEERS``, or itself when it has its rows already (reading them
    is no I/O). A subclass of it or of its ``RawQuery`` is refused: what it overrides would be bypassed."""
    if type(queryset) is not RawQuerySet:
        raise NotImplementedError(
            f"asyncopation evaluates Django's own RawQuerySet, not a {type(queryset).__qualname__}"
        )
    if type(queryset.query) is not RawQuery:
        raise NotImplementedError(
            f"asyncopation runs the statement of Django's own RawQuery, not of a {type(queryset.query).__qualname__}"
        )
    if dq.cached_result(queryset) is not None:
        return queryset
    clone = queryset._clone()
    dq.set_fetch_mode(clone, FETCH_RAISE_PEERS)
    return clone


def raw_alias(queryset: Any) -> str:
    """The alias of the statement, which Django resolved when it made the RawQuery."""
    return queryset.query.using


def statement(queryset: Any, wrapper: Any) -> tuple[str, Any]:
    """The SQL as it was given and the parameters, adapted as much as possible without their types."""
    params = queryset.query.params
    adapt = wrapper.ops.adapt_unknown_value
    if params is None:
        return queryset.query.sql, None
    if isinstance(params, Mapping):
        return queryset.query.sql, {key: adapt(value) for key, value in params.items()}
    return queryset.query.sql, tuple(adapt(value) for value in params)


def instances(
    queryset: Any, wrapper: Any, alias: str, names: Sequence[str], rows: list[tuple[Any, ...]]
) -> list[Any]:
    """The model instances of ``rows``, whose columns are ``names``."""
    model_cls = queryset.model
    converter = wrapper.introspection.identifier_converter
    # Fields with None "column" should be ignored (e.g. CompositePrimaryKey).
    model_fields = {
        converter(field.column): field for field in model_cls._meta.fields if field.column
    }
    columns = _translated([converter(name) for name in names], queryset.translations)
    init_fields = [field for column, field in model_fields.items() if column in columns]
    init_names = [field.attname for field in init_fields]
    init_positions = [columns.index(converter(field.column)) for field in init_fields]
    annotations = [
        (column, position) for position, column in enumerate(columns) if column not in model_fields
    ]
    if any(field.attname not in init_names for field in model_cls._meta.pk_fields):
        raise FieldDoesNotExist("Raw query must include the primary key")
    fields = [model_fields.get(column) for column in columns]
    values_of = _converted(queryset, wrapper, alias, fields, rows)
    fetch_mode = dq.queryset_fetch_mode(queryset)
    from_db = dq.from_db_callable(model_cls, fetch_mode, init_names)
    peers: list[Any] = []
    result = []
    for values in values_of:
        obj = from_db(alias, init_names, [values[position] for position in init_positions])
        if fetch_mode.track_peers and obj is not None:
            peers.append(weak_ref(obj))
            dq.set_peers(obj, peers)
        for column, position in annotations:
            setattr(obj, column, values[position])
        result.append(obj)
    return result


def _translated(columns: list[str], translations: Mapping[str, str]) -> list[str]:
    """``columns`` with the names ``raw(translations=...)`` maps; one that no column has is ignored."""
    for query_name, model_name in translations.items():
        if query_name in columns:
            columns[columns.index(query_name)] = model_name
    return columns


def _converted(queryset: Any, wrapper: Any, alias: str, fields: list[Any], rows: Any) -> Any:
    """``rows`` through the converters of the columns that are model fields."""
    compiler = wrapper.ops.compiler("SQLCompiler")(queryset.query, wrapper, alias)
    cols = [field.get_col(field.model._meta.db_table) if field else None for field in fields]
    converters = compiler.get_converters(cols)
    if converters:
        rows = compiler.apply_converters(rows, converters)
    if compiler.has_composite_fields(cols):
        rows = compiler.composite_fields_to_tuples(rows, cols)
    return rows

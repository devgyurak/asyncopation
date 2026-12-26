"""``KeyIn`` against Django's ``TupleIn`` over the same keys (tests/unit/compile/test_key_in.py)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from django.core.exceptions import EmptyResultSet, FullResultSet
from django.db import models
from django.db.models import F, Value
from django.db.models.expressions import ColPairs, RawSQL  # ty: ignore[missing-module-member]
from django.db.models.fields import tuple_lookups  # ty: ignore[missing-module-member]
from django.db.models.fields.tuple_lookups import TupleIn  # ty: ignore[import-not-found]

from asyncopation._django.lookups import KeyIn
from asyncopation.compile.scope import compile_scope
from harness.catalog.models import Author, Book, BookEdition, FieldZoo, Invoice
from tests.support.compile_wrappers import forget_compile_wrapper, make_wrapper, unique_alias
from tests.support.mysql_wrappers import VERSIONS, make_mysql_wrapper
from tests.support.oracle_wrappers import registered


class PlaceholderField(models.IntegerField):
    """A field that writes its own placeholder, as PostgreSQL's ArrayField does."""

    def get_placeholder_sql(self, value: Any, compiler: Any, connection: Any) -> Any:
        return "%s::int", (value,)


class Unequal:
    """A prepared value that refuses `==`, as a numpy array's truth value does."""

    def __eq__(self, other: object) -> bool:
        raise ValueError("no truth value")

    __hash__ = object.__hash__


UNEQUAL = Unequal()


class UnequalField(models.IntegerField):
    def get_db_prep_value(self, value: Any, connection: Any, prepared: bool = False) -> Any:
        return UNEQUAL


class CountingField(models.IntegerField):
    """Prepares every value to NULL and records it."""

    prepared: list[Any]

    def get_db_prep_value(self, value: Any, connection: Any, prepared: bool = False) -> Any:
        self.prepared.append(value)
        return None


class NothingField(models.IntegerField):
    """A field that prepares one value to NULL."""

    def get_db_prep_value(self, value: Any, connection: Any, prepared: bool = False) -> Any:
        return None if value == 2 else value


class EmptyField(models.IntegerField):
    """A field that raises for one value."""

    error: type[Exception] = EmptyResultSet

    def get_db_prep_value(self, value: Any, connection: Any, prepared: bool = False) -> Any:
        if value == 2:
            raise self.error
        return value


class FullField(EmptyField):
    error = FullResultSet


def _columns(model: Any, *names: str) -> tuple[Any, list[Any]]:
    return model, [model._meta.get_field(name) for name in names]


def _custom(field: Any) -> tuple[Any, list[Any]]:
    """``field`` in the place of the authors' id."""
    field.set_attributes_from_name("id")
    field.model = Author
    return Author, [field]


COLUMNS: dict[str, Any] = {
    "integer": lambda: _columns(Author, "id"),
    "text": lambda: _columns(Author, "name"),
    "uuid": lambda: _columns(Invoice, "id"),
    "decimal": lambda: _columns(FieldZoo, "decimal"),
    "datetime": lambda: _columns(FieldZoo, "datetime"),
    "composite": lambda: _columns(BookEdition, "book", "number"),
    "placeholder": lambda: _custom(PlaceholderField()),
    "prepared-to-none": lambda: _custom(NothingField()),
    "empty": lambda: _custom(EmptyField()),
    "full": lambda: _custom(FullField()),
    "unequal": lambda: _custom(UnequalField()),
}
EXPRESSIONS: dict[str, Any] = {
    "value": [(1,), (Value(2),)],
    "sql": [(1,), (RawSQL("%s + 1", [1]),)],
    "unresolved": [(F("id"),), (3,)],
}


def compiled(lookup_class: Any, columns: str, keys: Any, backend: str) -> tuple[Any, ...]:
    """The SQL, the parameters and their types, or the name of the exception."""
    model, fields = COLUMNS[columns]()
    return _compiled(lookup_class, model, fields, fields[0], keys, backend)


def _compiled(
    lookup_class: Any, model: Any, fields: Any, output_field: Any, keys: Any, backend: str
) -> tuple[Any, ...]:
    alias = unique_alias()
    if backend == "postgresql":
        wrapper: Any = make_wrapper(alias)
    elif backend.startswith("oracle-"):
        wrapper = registered(alias, backend.removeprefix("oracle-"))
    else:
        wrapper = make_mysql_wrapper(alias, VERSIONS[backend])
    lhs = ColPairs(model._meta.db_table, fields, fields, output_field)
    try:
        with compile_scope(alias, wrapper, autocommit=True):
            query = model._base_manager.filter(lookup_class(lhs, keys)).query
            sql, params = query.get_compiler(using=alias).as_sql()
    except Exception as exc:
        return ("raises", type(exc).__name__, str(exc))
    finally:
        forget_compile_wrapper(alias)
    return (sql, tuple(params), [type(p) for p in params])


def both(columns: str, keys: Any, backend: str) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    """What ``KeyIn`` and Django's ``TupleIn`` compile to."""
    return compiled(KeyIn, columns, keys, backend), compiled(TupleIn, columns, keys, backend)


def both_with_another_output_field(keys: Any) -> tuple[Any, Any]:
    """The same over a column with a placeholder whose `ColPairs` has the relation as its output
    field, as the ported prefetch builds it."""
    model, fields = COLUMNS["placeholder"]()
    relation = Book._meta.get_field("author")
    ours, django_s = (
        _compiled(lookup, model, fields, relation, keys, "postgresql")
        for lookup in (KeyIn, TupleIn)
    )
    return ours, django_s


def prepared_keys(lookup_class: Any, keys: Any) -> list[Any]:
    """The keys `get_db_prep_value` was called with while the filter compiled."""
    field: Any = CountingField()
    field.prepared = []
    model, fields = _custom(field)
    _compiled(lookup_class, model, fields, field, keys, "postgresql")
    return field.prepared


@dataclass(frozen=True)
class Lists:
    """The filter over more keys than one list of Oracle takes."""

    sizes: list[int]
    """How many keys each `IN` list has."""
    joined: str
    """The filter with every list as `[...]`."""
    params: tuple[Any, ...]


def lists_of(columns: str, keys: Any, backend: str = "oracle-23.26") -> Lists:
    sql, params, _types = compiled(KeyIn, columns, keys, backend)
    where = sql.partition(" WHERE ")[2].partition(" ORDER BY ")[0]
    key = r"\((?:%s|NULL)(?:, %s)*\)"
    written = re.findall(rf"IN \(({key}(?:, {key})*)\)", where)
    return Lists(
        [len(re.findall(key, one)) for one in written],
        re.sub(rf"IN \({key}(?:, {key})*\)", "IN [...]", where),
        params,
    )


def many_keys(count: int, *, width: int = 1) -> list[tuple[int, ...]]:
    return [tuple(range(n, n + width)) for n in range(1, count + 1)]


def flat(keys: Any) -> tuple[Any, ...]:
    return tuple(value for key in keys for value in key)


def subquery_keys() -> Any:
    return Author.objects.filter(name="ann").values("id").query


def expressions_built(monkeypatch: Any, columns: str, keys: Any) -> int:
    """How many ``Value`` expressions Django's method builds for ``KeyIn``."""
    built: list[Any] = []

    def counting(*args: Any, **kwargs: Any) -> Any:
        built.append(args)
        return Value(*args, **kwargs)

    monkeypatch.setattr(tuple_lookups, "Value", counting)
    compiled(KeyIn, columns, keys, "postgresql")
    return len(built)

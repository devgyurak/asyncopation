"""``KeyIn`` against Django's ``TupleIn`` over the same keys (tests/unit/compile/test_key_in.py)."""

from __future__ import annotations

from typing import Any

from django.db import models
from django.db.models import F, Value
from django.db.models.expressions import ColPairs  # ty: ignore[missing-module-member]
from django.db.models.fields import tuple_lookups  # ty: ignore[missing-module-member]
from django.db.models.fields.tuple_lookups import TupleIn  # ty: ignore[import-not-found]

from asyncopation._django.lookups import KeyIn
from asyncopation.compile.scope import compile_scope
from harness.catalog.models import Author, BookEdition, FieldZoo, Invoice
from tests.support.compile_wrappers import forget_compile_wrapper, make_wrapper, unique_alias
from tests.support.mysql_wrappers import VERSIONS, make_mysql_wrapper


class PlaceholderField(models.IntegerField):
    """A field that writes its own placeholder, as PostgreSQL's ArrayField does."""

    def get_placeholder_sql(self, value: Any, compiler: Any, connection: Any) -> Any:
        return "%s::int", (value,)


class NothingField(models.IntegerField):
    """A field that prepares one value to NULL."""

    def get_db_prep_value(self, value: Any, connection: Any, prepared: bool = False) -> Any:
        return None if value == 2 else value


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
}
EXPRESSIONS = {"value": [(1,), (Value(2),)], "column": [(F("id"),), (3,)]}


def compiled(lookup_class: Any, columns: str, keys: Any, backend: str) -> tuple[Any, ...]:
    """The SQL, the parameters and their types, or the name of the exception."""
    model, fields = COLUMNS[columns]()
    alias = unique_alias()
    wrapper = (
        make_wrapper(alias)
        if backend == "postgresql"
        else make_mysql_wrapper(alias, VERSIONS[backend])
    )
    lhs = ColPairs(model._meta.db_table, fields, fields, fields[0])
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

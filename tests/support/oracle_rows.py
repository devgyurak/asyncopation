"""The rows of a declared query compared with ``""`` on Oracle against those of ``filter()``, without a server.

An empty string is NULL on Oracle, so its columns have NULL where others have ``""``. The SQL of these queries is also
SQLite's, which runs it on tables with such columns; the statements are those of the Oracle wrapper.
"""

from __future__ import annotations

import random
import sqlite3
from collections import Counter
from typing import Any

from django.db import models
from django.db.models import Q
from hypothesis import reject
from hypothesis import strategies as st

from tests.support.oracle_wrappers import Build, filter_and_declared


class Country(models.Model):
    code = models.CharField(max_length=2, primary_key=True)
    name = models.CharField(max_length=10)
    size = models.IntegerField()

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return self.code


class City(models.Model):
    """A key that is text: compared with an empty string, alone or with a use of its relation."""

    name = models.CharField(max_length=10)
    country = models.ForeignKey(Country, models.CASCADE, null=True, related_name="+")
    home = models.ForeignKey(Country, models.CASCADE, related_name="+")

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return str(self.pk)


class Street(models.Model):
    name = models.CharField(max_length=10)
    city = models.ForeignKey(City, models.CASCADE, related_name="+")

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return self.name


class Host(models.Model):
    """``ip`` is a text for which Django does not take NULL and ``""`` for the same."""

    ip = models.GenericIPAddressField()
    name = models.CharField(max_length=10)
    size = models.IntegerField()
    parent = models.ForeignKey("self", models.CASCADE, null=True, related_name="+")

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return self.name


class Hut(models.Model):
    """A relation over a column that is a field of its own."""

    country_code = models.CharField(max_length=2)
    country = models.ForeignObject(
        Country, models.DO_NOTHING, from_fields=["country_code"], to_fields=["code"], related_name="+", null=True
    )  # fmt: skip

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return self.country_code


class Zone(models.Model):
    country = models.OneToOneField(Country, models.CASCADE, null=True, related_name="+")

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return str(self.pk)


class Spot(models.Model):
    """Its key is the key of a relation of the row it refers to."""

    zone = models.ForeignKey(Zone, models.CASCADE, to_field="country", related_name="+")

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return str(self.pk)


MODELS: tuple[type[models.Model], ...] = (Country, City, Street, Host, Hut, Zone, Spot)
CODES = "abcde"
NAMES = (None, "a", "b")

# For each model: the columns a `Param` is compared with, other conditions, and the relations another part uses.
type Conditions = tuple[tuple[str, Any], ...]
ROOTS: dict[type[models.Model], tuple[tuple[str, ...], Conditions, tuple[str, ...]]] = {
    City: (
        ("name", "country", "country__name", "home", "home__name"),
        (("name", "a"), ("name__isnull", False), ("country", "a"), ("country__isnull", False), ("country__name", "a"),
         ("country__name__isnull", True), ("home", "b"), ("home__isnull", False), ("home__name", "a"),
         ("country__size", 1), ("country__size__gt", 1), ("home__size", 1)),
        ("country", "home"),
    ),
    Street: (
        ("name", "city__name", "city__country", "city__country__name", "city__home"),
        (("name", "a"), ("city__name", "a"), ("city__name__isnull", False), ("city__country", "a"),
         ("city__country__isnull", True), ("city__country__name", "a"), ("city__home__name", "b"),
         ("city__country__size", 1), ("city__country__size__isnull", True)),
        ("city__country", "city__home"),
    ),
    Host: (
        ("ip", "parent__ip", "name", "parent__name"),
        (("ip", "a"), ("ip__isnull", False), ("parent__ip", "a"), ("parent__ip__isnull", False), ("parent__name", "a"),
         ("name__isnull", True), ("size", 1), ("parent__size", 1), ("parent__size__isnull", False),
         ("parent__parent__size", 1)),
        ("parent",),
    ),
    Hut: (
        ("country", "country_code", "country__name"),
        (("country_code", "a"), ("country__name", "a"), ("country__size", 1), ("country_code__isnull", False)),
        ("country",),
    ),
    Spot: (
        ("zone", "zone__country", "zone__country__name"),
        (("zone__country", "a"), ("zone__country__name", "a"), ("zone__country__size", 1), ("zone__country__isnull", False)),
        ("zone__country",),
    ),
}  # fmt: skip


def _conditions(root: type[models.Model]) -> st.SearchStrategy[Any]:
    """Trees of conditions: a leaf ``(lookup, value)``, or ``(connector, negated, left, right)``. A value is a
    ``Param`` when it is a name in a list."""
    columns, others, _relations = ROOTS[root]
    param = st.tuples(st.sampled_from(columns), st.sampled_from((["empty"], ["empty"], ["full"])))
    leaf = param | st.sampled_from(others)
    return st.recursive(
        leaf, lambda c: st.tuples(st.sampled_from(("AND", "OR")), st.booleans(), c, c), max_leaves=5
    )


def _queries(root: type[models.Model]) -> st.SearchStrategy[Any]:
    """The first filter compares with the empty value for certain."""
    columns, _others, relations = ROOTS[root]
    sure = st.tuples(st.sampled_from(columns), st.just(["empty"]))
    first = sure | st.tuples(st.sampled_from(("AND", "OR")), st.booleans(), sure, _conditions(root))
    step = st.tuples(st.booleans(), _conditions(root))
    return st.tuples(
        st.just(root),
        st.tuples(st.booleans(), first),
        st.lists(step, max_size=2),
        st.sampled_from(("", "select_related", "order_by", "values")),
        st.sampled_from(relations),
    )


QUERIES = st.sampled_from(list(ROOTS)).flatmap(_queries)


def _q(tree: Any, v: Any) -> Q:
    if len(tree) == 2:
        lookup, value = tree
        return Q((lookup, v(value[0]) if isinstance(value, list) else value))
    connector, negated, left, right = tree
    q = _q(left, v) & _q(right, v) if connector == "AND" else _q(left, v) | _q(right, v)
    return ~q if negated else q


def build_of(spec: Any) -> Build:
    root, first, steps, tail, relation = spec

    def build(v: Any) -> Any:
        queryset = root._default_manager.all()
        for exclude, tree in (first, *steps):
            queryset = queryset.exclude(_q(tree, v)) if exclude else queryset.filter(_q(tree, v))
        if tail == "select_related":
            return queryset.select_related(relation)
        if tail == "order_by":
            return queryset.order_by(f"{relation}__name")
        return queryset.values("pk", f"{relation}__name") if tail == "values" else queryset

    return build


def _value(field: Any, number: int, rnd: random.Random) -> Any:
    target = field
    while target.remote_field:
        target = target.target_field
    if isinstance(target, models.CharField) and target.primary_key:
        if field.primary_key or field.unique:
            return CODES[number]
        return rnd.choice((*CODES, None) if field.null else CODES)
    if isinstance(target, models.CharField):
        return rnd.choice(NAMES)
    if isinstance(target, models.GenericIPAddressField):
        return rnd.choice("ab")
    if field.primary_key:
        return number
    return rnd.choice((*range(len(CODES)), None) if field.null else range(len(CODES)))


def database(seed: int) -> sqlite3.Connection:
    """The tables with five rows each, as Oracle would have them: a text without characters is NULL."""
    rnd = random.Random(seed)
    connection = sqlite3.connect(":memory:")
    for model in MODELS:
        fields = model._meta.local_concrete_fields
        columns = ", ".join(f'"{field.column}"' for field in fields)
        connection.execute(f'CREATE TABLE "{model._meta.db_table}" ({columns})')
        connection.executemany(
            f'INSERT INTO "{model._meta.db_table}" VALUES ({", ".join("?" * len(fields))})',
            [[_value(field, number, rnd) for field in fields] for number in range(len(CODES))],
        )
    return connection


def _rows(connection: sqlite3.Connection, statement: tuple[str, tuple[Any, ...]]) -> Counter[Any]:
    sql, params = statement
    return (
        Counter(connection.execute(sql.replace("%s", "?"), params).fetchall()) if sql else Counter()
    )


def rows_of_filter_and_declared(spec: Any, seeds: range) -> tuple[list[Any], list[Any]]:
    """For each of ``seeds``, the rows of ``filter()`` and of the declared query, which was evaluated with other
    values before. A query that is refused is no example: other tests say which ones are."""
    try:
        expected, found = filter_and_declared(
            build_of(spec), {"empty": "a", "full": "b"}, {"empty": "", "full": "a"}
        )
    except ValueError:
        reject()
    databases = [database(seed) for seed in seeds]
    try:
        return [_rows(db, expected[1]) for db in databases], [
            _rows(db, found[1]) for db in databases
        ]
    finally:
        for db in databases:
            db.close()

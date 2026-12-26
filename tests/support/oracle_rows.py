"""The rows of a declared query compared with ``""`` on Oracle against those of ``filter()``, without a server.

An empty string is NULL on Oracle, so its columns have NULL where others have ``""``. The SQL of these queries is also
SQLite's, which runs it on tables with such columns; the statements are those of the Oracle wrapper.
"""

from __future__ import annotations

import random
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from typing import Any

from django.db import models
from django.db.models import Case, Count, F, FilteredRelation, Q, Value, When
from django.db.models.functions import Coalesce
from hypothesis import strategies as st

from tests.support.oracle_wrappers import Build, filter_and_declared


class Country(models.Model):
    code = models.CharField(max_length=2, primary_key=True)
    name = models.CharField(max_length=10)
    size = models.IntegerField()
    area = models.FloatField(null=True)
    rich = models.BooleanField()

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


class Walk(models.Model):
    """Its relation may be missing, and the ones behind it may not."""

    street = models.ForeignKey(Street, models.CASCADE, null=True, related_name="+")

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return str(self.pk)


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

    zone = models.ForeignKey(Zone, models.CASCADE, to_field="country", null=True, related_name="+")

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return str(self.pk)


class Post(models.Model):
    """As ``Spot``, with a key that is never NULL: the relation that may be missing is the second one."""

    zone = models.ForeignKey(Zone, models.CASCADE, to_field="country", related_name="+")

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return str(self.pk)


class Tent(models.Model):
    country = models.ForeignKey(
        Country, models.DO_NOTHING, null=True, db_constraint=False, related_name="+"
    )

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return str(self.pk)


class Camp(models.Model):
    """Its relation has no constraint: the key may refer to no row."""

    name = models.CharField(max_length=10)
    country = models.ForeignKey(Country, models.DO_NOTHING, db_constraint=False, related_name="+")

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return self.name


class Guest(models.Model):
    camp = models.ForeignKey(Camp, models.CASCADE, null=True, related_name="+")

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return str(self.pk)


MODELS: tuple[type[models.Model], ...] = (
    Country, City, Street, Walk, Host, Hut, Tent, Camp, Guest, Zone, Spot,
)  # fmt: skip
CODES = "abcde"
NAMES = (None, "a", "b")
HUGE = 10**12  # more than the column holds: `<` is always true, and Django writes no SQL

type Model = type[models.Model]
type Condition = tuple[str, Any]


@dataclass(frozen=True)
class Root:
    """What the random queries of a model are made of."""

    params: tuple[str, ...]  # the columns that are compared with a `Param`
    plain: tuple[Condition, ...]  # conditions that a declared query follows an empty string with
    relations: tuple[str, ...]  # what `select_related()`, the ordering or `values()` use
    refused_params: tuple[str, ...] = ()  # those that are refused in some or all queries
    others: tuple[Condition, ...] = ()  # and such conditions


ROOTS: dict[Model, Root] = {
    City: Root(
        params=("name", "country", "country__name", "home__name"),
        plain=(
            ("name", "a"), ("name__isnull", False), ("country", "a"), ("country__isnull", False), ("country__name", "a"),
            ("country__name__isnull", True), ("country__name__gt", "a"), ("country__name__in", ["a", "x"]),
            ("country__in", ["a", "b"]), ("country__size__isnull", True), ("home", "b"), ("home__isnull", False),
            ("home__name", "a"), ("home__size", 1), ("home__size__lt", HUGE), ("name", F("home__name")),
            ("country__area", 1.0), ("country__area__gt", 1.0), ("country__area__in", [1.0, 2.0]), ("home__rich", True),
        ),
        relations=("country", "home"),
        refused_params=("home",),
        others=(
            ("country__size", 1), ("country__size__gt", 1), ("country__size__lt", HUGE),
            ("name", F("country__name")), ("name", Coalesce(F("country__name"), Value("a"))),
            ("country__name", F("name")), ("home__size", F("country__size")), ("country__name__in", [F("name"), "a"]),
            ("country__size__range", (0, 2)), ("country__size__in", [1, 2]), ("country__rich", True), ("country__rich", False),
        ),
    ),
    Street: Root(
        params=("name", "city__name", "city__country", "city__country__name"),
        plain=(
            ("name", "a"), ("city__name", "a"), ("city__name__isnull", False), ("city__country", "a"),
            ("city__country__isnull", True), ("city__country__name", "a"), ("city__home__name", "b"),
            ("city__country__size__isnull", True), ("city", 1), ("city__home__size", 1),
        ),
        relations=("city__country", "city__home"),
        refused_params=("city__home",),
        others=(("city__country__size", 1), ("city__country__size__lt", HUGE)),
    ),
    Walk: Root(
        params=("street__name", "street__city__name", "street__city__home__name", "street__city__country__name"),
        plain=(
            ("street__name", "a"), ("street__city__name", "b"), ("street", 1), ("street__isnull", False),
            ("street__city__home__name", "a"), ("street__city__home__size__isnull", True), ("street__in", [1, 2]),
        ),
        relations=("street", "street__city", "street__city__home"),
        refused_params=("street__city__home",),
        others=(("street__city__home__size", 1), ("street__city", 1), ("street__lt", HUGE)),
    ),
    Host: Root(
        params=("ip", "name", "parent__name", "parent__parent__name"),
        plain=(
            ("ip", "a"), ("ip__isnull", False), ("parent__ip__isnull", False), ("parent__name", "a"),
            ("name__isnull", True), ("size", 1), ("parent", 1), ("parent__parent", 2), ("size__gt", F("id")),
        ),
        relations=("parent", "parent__parent"),
        refused_params=("parent__ip",),
        others=(("parent__ip", "a"), ("parent__size", 1), ("parent__parent__size", 1)),
    ),
    Spot: Root(
        params=("zone", "zone__country", "zone__country__name"),
        plain=(
            ("zone", "a"), ("zone__country", "a"), ("zone__country__name", "a"), ("zone__country__isnull", False),
            ("zone__country__size__isnull", True),
        ),
        relations=("zone__country",),
        others=(("zone__country__size", 1),),
    ),
    Hut: Root(
        params=("country_code",),
        plain=(("country_code__isnull", False),),
        relations=("country",),
        refused_params=("country", "country__name"),
        others=(("country_code", "a"), ("country", "a"), ("country__name", "a"), ("country__size", 1)),
    ),
    Tent: Root(
        params=("country__name",),
        plain=(("country__isnull", False),),
        relations=("country",),
        refused_params=("country",),
        others=(("country", "gone"), ("country__name", "a")),
    ),
    Guest: Root(
        params=("camp__name",),
        plain=(("camp", 1), ("camp__isnull", False), ("camp__name", "a")),
        relations=("camp__country",),
        refused_params=("camp__country",),
        others=(("camp__country", "a"), ("camp__country__name", "a")),
    ),
}  # fmt: skip


def _conditions(
    params: tuple[str, ...], others: tuple[Condition, ...], connectors: tuple[str, ...]
) -> st.SearchStrategy[Any]:
    """Trees of conditions: a leaf ``(lookup, value)``, or ``(connector, negated, left, right)``. A value is a
    ``Param`` when it is a name in a list of one."""
    param = st.tuples(st.sampled_from(params), st.sampled_from((["empty"], ["empty"], ["full"])))
    leaf = param | st.sampled_from(others)
    return st.recursive(
        leaf,
        lambda c: st.tuples(st.sampled_from(connectors), st.booleans(), c, c),
        max_leaves=5,
    )


def _queries(
    model: Model, params: tuple[str, ...], tree: st.SearchStrategy[Any], kinds: tuple[str, ...]
) -> st.SearchStrategy[Any]:
    """One filter compares with the empty value for certain."""
    sure = st.tuples(st.sampled_from(params), st.just(["empty"]))
    first = sure | st.tuples(st.sampled_from(("AND", "OR")), st.booleans(), sure, tree)
    steps = st.lists(st.tuples(st.sampled_from(kinds), tree), max_size=2)
    return st.tuples(
        st.just(model),
        st.tuples(steps, st.tuples(st.sampled_from(("filter", "exclude")), first), steps).map(
            lambda parts: (*parts[0], parts[1], *parts[2])
        ),
        st.sampled_from(("", "select_related", "order_by", "values")),
        st.sampled_from(ROOTS[model].relations),
    )


def _plain_queries(model: Model) -> st.SearchStrategy[Any]:
    root = ROOTS[model]
    tree = _conditions(root.params, root.plain, ("AND", "OR"))
    return _queries(model, root.params, tree, ("filter", "exclude") * 3 + ("and", "or"))


def _any_queries(model: Model) -> st.SearchStrategy[Any]:
    root = ROOTS[model]
    params = root.params + root.refused_params
    tree = _conditions(params, root.plain + root.others, ("AND", "OR", "AND", "OR", "XOR"))
    kinds = ("filter", "exclude") * 8 + (
        "alias", "case", "count", "relation", "case_filter", "and", "or", "and_alias", "or_alias",
    )  # fmt: skip
    return _queries(model, params, tree, kinds)


# A declared query of the first kind is never refused. One of the second may be, and may not find other rows.
# The others have a relation without a constraint.
PLAIN_QUERIES = st.sampled_from([City, Street, Walk, Host, Spot]).flatmap(_plain_queries)
ANY_QUERIES = st.sampled_from(list(ROOTS)).flatmap(_any_queries)


def _q(tree: Any, v: Any) -> Q:
    if len(tree) == 2:
        lookup, value = tree
        is_param = isinstance(value, list) and value[0] in ("empty", "full")
        return Q((lookup, v(value[0]) if is_param else value))
    connector, negated, left, right = tree
    q = Q(_q(left, v), _q(right, v), _connector=connector)
    return ~q if negated else q


def _without_params(tree: Any) -> Any:
    """``tree`` with a value for each ``Param``: only a filter can have one."""
    if len(tree) == 2:
        return (tree[0], "a") if tree[1] in (["empty"], ["full"]) else tree
    return (*tree[:2], _without_params(tree[2]), _without_params(tree[3]))


def _step(queryset: Any, number: int, kind: str, tree: Any, relation: str, v: Any) -> Any:
    if kind == "filter":
        return queryset.filter(_q(tree, v))
    if kind == "exclude":
        return queryset.exclude(_q(tree, v))
    if kind in ("and", "or"):  # another QuerySet, with a filter of its own
        other = queryset.model._default_manager.exclude(_q(tree, v))
        return queryset & other if kind == "and" else queryset | other
    name = f"extra{number}"
    if kind in ("and_alias", "or_alias"):  # the alias is gone, and the filter on it stays
        other = _step(queryset.model._default_manager.all(), number, "alias", tree, relation, v)
        return queryset & other if kind == "and_alias" else queryset | other
    if kind == "alias":  # a filter on it looks like one on the column
        column = f"{relation}__name" if number % 2 else ROOTS[queryset.model].params[0]
        return queryset.alias(**{name: F(column)}).exclude(Q((name, v("empty"))) & _q(tree, v))
    if kind == "relation":
        filtered = FilteredRelation(relation.split("__", 1)[0])
        return queryset.annotate(**{name: filtered}).filter(
            Q((f"{name}__isnull", False)) | _q(tree, v)
        )
    condition = _q(_without_params(tree), v)
    if kind == "count":
        return queryset.annotate(**{name: Count("pk", filter=condition)})
    case = Case(
        When(condition, then=Value(True)), default=Value(False), output_field=models.BooleanField()
    )
    return queryset.filter(case) if kind == "case_filter" else queryset.annotate(**{name: case})


def build_of(spec: Any) -> Build:
    model, steps, tail, relation = spec

    def build(v: Any) -> Any:
        queryset = model._default_manager.all()
        for number, (kind, tree) in enumerate(steps):
            queryset = _step(queryset, number, kind, tree, relation, v)
        if tail == "select_related":
            return queryset.select_related(relation)
        if tail == "order_by":
            return queryset.order_by(f"{relation}__name", "pk")
        return queryset.values("pk", f"{relation}__name") if tail == "values" else queryset

    return build


type Rows = dict[Any, list[Any]]


def _value(field: Any, number: int, rows: Rows, rnd: random.Random) -> Any:
    """A key refers to a row that is there where a constraint says so."""
    if field.remote_field:
        keys = [key for key in rows[field.target_field] if key is not None]
        if not field.db_constraint:
            keys = [*keys, "gone"]
        if field.unique:  # each key once
            keys = [keys[number]]
        return rnd.choice([*keys, None] if field.null else keys)
    if isinstance(field, models.CharField):
        if field.name == "country_code":  # the key of a relation without a constraint
            return rnd.choice([*CODES, None, "gone"])
        return CODES[number] if field.primary_key else rnd.choice(NAMES)
    if isinstance(field, models.GenericIPAddressField):
        return rnd.choice("ab")
    if isinstance(field, models.BooleanField):
        return rnd.randrange(2)
    if field.null:
        return rnd.choice((None, 1, 2))
    return number if field.primary_key else rnd.randrange(len(CODES))


def database(seed: int) -> sqlite3.Connection:
    """The tables with five rows each, as Oracle would have them: a text without characters is NULL."""
    rnd = random.Random(seed)
    connection = sqlite3.connect(":memory:")
    rows: Rows = {}
    for model in MODELS:
        fields = model._meta.local_concrete_fields
        for field in fields:  # the key comes first, which a relation to the model itself refers to
            rows[field] = [_value(field, number, rows, rnd) for number in range(len(CODES))]
        columns = ", ".join(f'"{field.column}"' for field in fields)
        connection.execute(f'CREATE TABLE "{model._meta.db_table}" ({columns})')
        connection.executemany(
            f'INSERT INTO "{model._meta.db_table}" VALUES ({", ".join("?" * len(fields))})',
            list(zip(*(rows[field] for field in fields), strict=True)),
        )
    return connection


def _rows(connection: sqlite3.Connection, statement: tuple[str, tuple[Any, ...]]) -> list[Any]:
    """The rows in their order where the statement has one, and sorted otherwise."""
    sql, params = statement
    rows = connection.execute(sql.replace("%s", "?"), params).fetchall() if sql else []
    return rows if sql.rfind("ORDER BY") > sql.rfind(")") else sorted(rows, key=repr)


def statements_of(spec: Any) -> tuple[Any, Any]:
    """What ``filter()`` compiles for the empty value, and what the declared query does after another evaluation."""
    expected, found = filter_and_declared(
        build_of(spec), {"empty": "a", "full": "b"}, {"empty": "", "full": "a"}
    )
    return expected[1], found[1]


def rows_of_filter_and_declared(spec: Any, seeds: range) -> tuple[list[Any], list[Any]]:
    """The rows of :func:`statements_of` for each of ``seeds``."""
    expected, found = statements_of(spec)
    theirs, ours = [], []
    for seed in seeds:
        with closing(database(seed)) as connection:
            theirs.append(_rows(connection, expected))
            ours.append(_rows(connection, found))
    return theirs, ours


def rows_unless_refused(spec: Any, seeds: range) -> tuple[list[Any], list[Any]]:
    """As :func:`rows_of_filter_and_declared`; nothing twice for a query that is refused for its empty string, or that
    ``declare()`` does not take."""
    try:
        return rows_of_filter_and_declared(spec, seeds)
    except NotImplementedError:
        return [], []
    except ValueError as error:
        if "which is NULL on Oracle" not in str(error):
            raise
        return [], []


def has_missing_relations(model: Model, seeds: range) -> bool:
    """Whether the data has rows of ``model`` with and without the first relation of its random queries."""
    queryset = model._default_manager.values_list("pk", f"{ROOTS[model].relations[0]}__pk")
    statement = filter_and_declared(lambda _v: queryset, {})[0][0]
    keys = []
    for seed in seeds:
        with closing(database(seed)) as connection:
            keys += [key for _pk, key in _rows(connection, statement)]
    return None in keys and any(key is not None for key in keys)

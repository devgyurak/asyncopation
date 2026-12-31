"""Declared queries against the QuerySet with the values in it: the sync ORM's rows and Django's SQL (#121)."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import gc
import json
import sys
import weakref
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any, ClassVar
from unittest import mock

from django.apps import AppConfig
from django.apps.registry import Apps
from django.contrib.contenttypes.prefetch import (  # ty: ignore[import-not-found] - not in the stubs
    GenericPrefetch,
)
from django.contrib.postgres.fields import ArrayField
from django.db import connections, models
from django.db.models import (
    BooleanField,
    Case,
    Count,
    Exists,
    ExpressionWrapper,
    F,
    FilteredRelation,
    Func,
    OuterRef,
    Prefetch,
    Q,
    QuerySet,
    Value,
    When,
    Window,
)
from django.db.models.functions import Cast, Coalesce, Greatest, Lower, RowNumber, TruncDate
from django.db.models.lookups import Exact, GreaterThanOrEqual, LessThan
from django.db.models.sql.compiler import SQLCompiler
from django.db.models.sql.constants import INNER
from django.db.models.sql.datastructures import Join
from django.db.models.sql.query import Query as SqlQuery
from django.db.models.sql.where import WhereNode
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from asyncopation import Param, aq, async_atomic, declare
from asyncopation._django import params
from asyncopation.connection import lifecycle
from asyncopation.engine.compiled import compile_query
from asyncopation.testing import capture_queries
from harness.catalog.models import (
    Author,
    Book,
    BookEdition,
    Category,
    Comment,
    FieldZoo,
    Passport,
    Restaurant,
    Tag,
)
from harness.settings import VENDOR
from tests.support.alist_cases import ALIAS
from tests.support.compile_wrappers import make_wrapper
from tests.support.read_api import SYNC_NAMES, Reading, async_reading, sync_reading
from tests.support.seeded import in_sync
from tests.support.snapshot import snapshot_result

type Values = dict[str, Any]
type Build = Callable[[Callable[[str], Any]], QuerySet[Any]]

HUGE = 10**30


@dataclass(frozen=True)
class Query:
    """``build(v)`` is the QuerySet with ``v(name)`` in the place of each value; ``values`` are evaluated in
    turn; ``kept`` is how many of them use the SQL of an earlier one; ``rows`` is whether any gives a row (a
    comparison of nothing with nothing proves nothing)."""

    build: Build
    values: tuple[Values, ...]
    kept: int
    rows: bool = True

    def declared(self) -> Any:
        return declare(self.build(Param))

    def plain(self, values: Values) -> QuerySet[Any]:
        return self.build(values.__getitem__)


class OwnFunction(Func):
    """An expression of the project: its SQL may depend on anything."""

    function = "LOWER"
    arity = 1
    output_field = models.CharField()


@dataclass(frozen=True)
class Key:
    """The primary key, or another field, of a seeded row: a key differs from run to run. Read by
    :func:`seeded`."""

    model: Any
    index: int
    as_text: bool = False
    field: str = "pk"

    def read(self) -> Any:
        key = self.model.objects.order_by("pk").values_list(self.field, flat=True)[self.index]
        return str(key) if self.as_text else key


async def seeded(query: Query) -> Query:
    """``query`` with the keys that are in the database."""

    def read() -> tuple[Values, ...]:
        return tuple(
            {name: v.read() if isinstance(v, Key) else v for name, v in values.items()}
            for values in query.values
        )

    return replace(query, values=await in_sync(read))


def _by_pk(model: Any = Book, *, kept: int = 2, **more: Any) -> tuple[tuple[Values, ...], int]:
    return tuple({"pk": Key(model, index), **more} for index in (0, 1, 2)), kept


_FIRST, _SECOND = Key(Book, 0, field="pages"), Key(Book, 1, field="pages")
_PAGES = tuple({"pages": pages} for pages in (0, 1, 2))


QUERIES: dict[str, Query] = {
    "pk": Query(lambda v: Book.objects.filter(pk=v("pk")), *_by_pk()),
    "pk-given-as-text": Query(
        lambda v: Book.objects.filter(pk=v("pk")),
        ({"pk": Key(Book, 0)}, {"pk": Key(Book, 1, as_text=True)}),
        1,
    ),
    "no-such-row": Query(
        lambda v: Book.objects.filter(pk=v("pk")), ({"pk": -5}, {"pk": 0}), 1, rows=False
    ),
    "outside-the-range-between": Query(
        lambda v: Book.objects.filter(pages=v("pages")),
        ({"pages": _FIRST}, {"pages": HUGE}, {"pages": -HUGE}, {"pages": _SECOND}),
        1,
    ),
    "outside-the-range-first": Query(
        lambda v: Book.objects.filter(pages=v("pages")),
        ({"pages": HUGE}, {"pages": _FIRST}, {"pages": _SECOND}),
        1,
    ),
    "above-every-number": Query(
        lambda v: Book.objects.filter(pages__lt=v("pages")),
        ({"pages": HUGE}, {"pages": 150}, {"pages": HUGE}, {"pages": 200}),
        1,
    ),
    "a-float-for-an-integer": Query(
        lambda v: Book.objects.filter(pages__gte=v("low"), pages__lt=v("high")),
        ({"low": 100.5, "high": 300}, {"low": 100, "high": 200.5}),
        1,
    ),
    "exclude": Query(lambda v: Book.objects.exclude(pk=v("pk")), *_by_pk()),
    "exclude-a-nullable-column": Query(
        lambda v: Restaurant.objects.exclude(owner=v("pk")), *_by_pk(Author)
    ),
    "or": Query(
        lambda v: Book.objects.filter(Q(pk=v("pk")) | ~Q(pages__lte=v("pages"))),
        *_by_pk(pages=200),
    ),
    "twice": Query(
        lambda v: Book.objects.filter(Q(pk=v("pk")) | Q(author=v("pk"))),
        *_by_pk(),
    ),
    "foreign-key": Query(lambda v: Book.objects.filter(author=v("pk")), *_by_pk(Author)),
    "foreign-key-column": Query(
        lambda v: Book.objects.filter(author_id__gt=v("pk")), *_by_pk(Author)
    ),
    "foreign-key-to-a-field": Query(
        lambda v: Passport.objects.filter(author=v("email")),
        tuple({"email": f"author-{n}@example.com"} for n in (0, 1, 3)),
        2,
    ),
    "join": Query(
        lambda v: Book.objects.filter(author__publisher__country=v("country")),
        ({"country": "KR"}, {"country": "US"}, {"country": "%"}),
        2,
    ),
    "many-to-many": Query(
        lambda v: Book.objects.filter(tags__name=v("tag"), pages__gt=v("pages")),
        ({"tag": "tag-0", "pages": 0}, {"tag": "tag-1", "pages": 150}),
        1,
    ),
    "generic": Query(
        lambda v: Comment.objects.filter(book__pages__gt=v("pages")),
        ({"pages": 0}, {"pages": 200}),
        1,
    ),
    "parent-table": Query(
        lambda v: Restaurant.objects.filter(pk__lte=v("pk")), *_by_pk(Restaurant)
    ),
    "select-related": Query(
        lambda v: Category.objects.select_related("parent__parent").filter(pk__gte=v("pk")),
        *_by_pk(Category),
    ),
    "prefetch": Query(
        lambda v: Author.objects.prefetch_related("books__tags").filter(pk=v("pk")), *_by_pk(Author)
    ),
    "only": Query(lambda v: Book.objects.only("title").filter(pk=v("pk")), *_by_pk()),
    "values": Query(
        lambda v: Book.objects.filter(author=v("pk")).values("title", "author__name"),
        *_by_pk(Author),
    ),
    "values-list": Query(
        lambda v: Book.objects.filter(author=v("pk")).values_list("pk", "title"), *_by_pk(Author)
    ),
    "named": Query(
        lambda v: Book.objects.filter(author=v("pk")).values_list("pk", "title", named=True),
        *_by_pk(Author),
    ),
    "flat": Query(
        lambda v: Book.objects.filter(author=v("pk")).values_list("title", flat=True),
        *_by_pk(Author),
    ),
    "slice": Query(lambda v: Book.objects.filter(pk__gt=v("pk")).order_by("-pk")[1:4], *_by_pk()),
    "distinct": Query(
        lambda v: Book.objects.filter(pages__gt=v("pages")).values("author").distinct(), _PAGES, 2
    ),
    "other-parameters": Query(
        lambda v: (
            Book.objects.annotate(one=Value("a%s"), shown=Lower("title"))
            .exclude(title__contains="%")
            .filter(pages__gt=10, pk__gt=v("pk"))
            .filter(pages__lt=10_000)
        ),
        *_by_pk(),
    ),
    "group-by": Query(
        lambda v: (
            Book.objects.filter(pages__gt=v("pages"))
            .values("author")
            .annotate(n=Count("pk"))
            .filter(n__gt=1)
            .order_by("author")
        ),
        _PAGES,
        2,
    ),
    "window": Query(
        lambda v: Book.objects.filter(pk__gt=v("pk")).annotate(
            row=Window(RowNumber(), order_by=F("pk").asc())
        ),
        *_by_pk(),
    ),
    "f-expression": Query(
        lambda v: Book.objects.filter(pk__gt=v("pk"), pages__gt=F("pages") - 1).order_by(
            F("price").desc(), "pk"
        ),
        *_by_pk(),
    ),
    "the-second-query-of-a-prefetch": Query(
        lambda v: Author.objects.prefetch_related(
            Prefetch("books", Book.objects.order_by("-title"), to_attr="titles")
        ).filter(pk=v("pk")),
        *_by_pk(Author),
    ),
    "empty-for-every-value": Query(
        lambda v: Book.objects.filter(pk=v("pk"), pk__in=[]), *_by_pk(kept=0), rows=False
    ),
    "a-part-empty-for-every-value": Query(
        lambda v: Book.objects.filter(Q(pk=v("pk"), pk__in=[]) | Q(pk__lt=v("pk"))), *_by_pk()
    ),
    # Compiled for every value: nothing is kept.
    "window-filter": Query(
        lambda v: (
            Book.objects.annotate(row=Window(RowNumber(), order_by=F("pk").asc()))
            .filter(row__lte=3, pk__gt=v("pk"))
            .values("pk", "row")
        ),
        *_by_pk(kept=0),
    ),
    "subquery": Query(
        lambda v: Author.objects.filter(
            Exists(Book.objects.filter(author=OuterRef("pk"))), pk=v("pk")
        ),
        *_by_pk(Author, kept=0),
    ),
    "time-zone": Query(
        lambda v: Book.objects.filter(pk=v("pk")).annotate(day=TruncDate("published_at")),
        *_by_pk(kept=0),
    ),
    "own-expression": Query(
        lambda v: Book.objects.filter(pk=v("pk")).annotate(low=OwnFunction("title")),
        *_by_pk(kept=0),
    ),
    "own-expression-in-an-expression": Query(
        lambda v: Book.objects.filter(pk=v("pk")).order_by(Lower(OwnFunction("title")).desc()),
        *_by_pk(kept=0),
    ),
}

ZOO_FIELDS = (
    "char",
    "text",
    "small",
    "integer",
    "big",
    "positive",
    "floating",
    "decimal",
    "date",
    "datetime",
    "time",
    "duration",
    "uuid",
    "slug",
    "ip",
    "nullable_char",
)
EMPTY_KEY = Query(
    lambda v: Passport.objects.filter(author=v("email")),
    ({"email": "author-0@example.com"}, {"email": ""}, {"email": "author-1@example.com"}),
    2,
)
# Django compares the text of an NCLOB through `DBMS_LOB.SUBSTR`, which fails for every row when one has more than 4000 bytes.
COMPARED_ZOO_FIELDS = tuple(name for name in ZOO_FIELDS if (VENDOR, name) != ("oracle", "text"))


async def zoo_query(field: str) -> Query:
    """``field`` compared with the values the seeded rows have for it, and with each other lookup."""

    def values() -> list[Any]:
        rows = FieldZoo.objects.order_by("pk").values_list(field, flat=True)
        nothing = (None, "") if VENDOR == "oracle" else (None,)  # `""` is NULL there
        return [value for value in rows if value not in nothing]

    found = await in_sync(values)
    return Query(
        lambda v: (
            FieldZoo.objects.filter(**{field: v("same")})
            | FieldZoo.objects.filter(
                **{f"{field}__gt": v("low"), f"{field}__gte": v("low")}
            ).exclude(**{f"{field}__lte": v("low")})
        ),
        tuple({"same": value, "low": found[0]} for value in found),
        len(found) - 1,
    )


@dataclass(frozen=True)
class Compared:
    declared: tuple[Reading, ...]
    django_s: tuple[Reading, ...]
    statements: tuple[Any, ...]  # the SQL, the parameters and the kind of each evaluation
    django_statements: tuple[Any, ...]
    kept: int

    @property
    def rows(self) -> int:
        return sum(_has_rows(reading.value) for reading in self.declared)

    @property
    def errors(self) -> int:
        return sum(reading.error is not None for reading in self.declared)


def _has_rows(value: Any) -> bool:
    return value not in (None, snapshot_result([]), snapshot_result(None))


async def compare_declared(query: Query, op: str = "alist") -> Compared:
    """One declared query evaluated with each of the values, and a new QuerySet of Django's for each."""
    declared, ours, theirs = query.declared(), [], []
    for values in query.values:
        ours.append(await async_reading(lambda values=values: getattr(declared, op)(**values)))
        theirs.append(
            await sync_reading(lambda values=values: _evaluate(query.plain(values), SYNC_NAMES[op]))
        )
    statements, django_statements, kept = _compiled(query)
    return Compared(tuple(ours), tuple(theirs), statements, django_statements, kept)


async def statements_of(query: Query, op: str) -> tuple[list[Any], list[Any]]:
    """What is sent for each of the values: by one declared query, and by ``aq()``."""
    declared, ours, theirs = query.declared(), [], []
    for values in query.values:
        with capture_queries(ALIAS, params=True) as sent:
            await getattr(declared, op)(**values)
        ours.append([(q.sql, q.params) for q in sent])
        with capture_queries(ALIAS, params=True) as sent:
            await getattr(aq(query.plain(values)), op)()
        theirs.append([(q.sql, q.params) for q in sent])
    return ours, theirs


def _evaluate(queryset: QuerySet[Any], op: str) -> Any:
    return list(queryset) if op == "list" else getattr(queryset, op)()


def _compiled(query: Query) -> tuple[tuple[Any, ...], tuple[Any, ...], int]:
    """The statements for each of the values, and how many used an earlier compilation."""
    wrapper = lifecycle.compile_wrapper(ALIAS)
    declared = query.declared()._all
    ours, theirs, compilers = [], [], []
    for values in query.values:
        compiled = declared.compile(values, ALIAS, autocommit=True)
        queryset = aq(query.plain(values)).queryset
        django_s = compile_query(queryset, wrapper, alias=ALIAS, autocommit=True)
        ours.append((compiled.sql, compiled.params, compiled.kind))
        theirs.append((django_s.sql, django_s.params, django_s.kind))
        compilers.append(id(compiled.compiler)) if compiled.sql else compilers.append(None)
        keep_alive.append(compiled)
    keep_alive.clear()
    used = [compiler for compiler in compilers if compiler is not None]
    return tuple(ours), tuple(theirs), len(used) - len(set(used))


keep_alive: list[Any] = []  # so that no compiler gets the id of an earlier one


_NUMBERED = Window(RowNumber(), order_by=F("pk").asc())
_DAY = dt.date(2026, 1, 1)

# Queries with the active time zone in their SQL.
ZONED: dict[str, Build] = {
    "select": lambda v: Book.objects.annotate(day=TruncDate("published_at")).filter(pk=v("pk")),
    "order-by": lambda v: Book.objects.order_by(TruncDate("published_at"), "pk").filter(pk=v("pk")),
    "filter": lambda v: Book.objects.filter(published_at__date=_DAY, pk=v("pk")),
    "subquery": lambda v: Book.objects.filter(
        pk__in=Book.objects.filter(published_at__date=_DAY).values("pk"), pk=v("pk")
    ),
    "exists": lambda v: Book.objects.filter(
        Exists(Book.objects.filter(published_at__date=_DAY, pk=OuterRef("pk"))), pk=v("pk")
    ),
    "filtered-relation": lambda v: Author.objects.annotate(
        found=FilteredRelation("books", condition=Q(books__published_at__date=_DAY))
    ).filter(found__pages__gt=1, pk=v("pk")),
    # The bounds of a year, without the time zone of the expression in the SQL.
    "year": lambda v: Book.objects.filter(published_at__year=2026, pk=v("pk")),
    "iso-year": lambda v: Book.objects.filter(published_at__iso_year__gte=2026, pk=v("pk")),
    "hour": lambda v: Book.objects.filter(published_at__hour=1, pk=v("pk")),
    "beside-a-window-filter": lambda v: (
        Book.objects.annotate(row=_NUMBERED)
        .filter(row=1, published_at__date=_DAY, pk=v("pk"))
        .values("pk")
    ),
}
ZONED_WITHOUT_PARAM: dict[str, Build] = {
    "union": lambda v: (
        Book.objects.order_by()
        .filter(published_at__date=_DAY)
        .values("pk")
        .union(Book.objects.order_by().filter(pk=1).values("pk"))
    ),
}


def in_time_zones(wrapper: Any, name: str, zones: tuple[str, ...]) -> tuple[list[Any], list[Any]]:
    """The SQL and the parameters in each active time zone: (one declared query, a new one each time)."""
    build, values = {**ZONED, **ZONED_WITHOUT_PARAM}[name], {"pk": 1} if name in ZONED else {}
    declared, ours, expected = declare(build(Param)), [], []
    for zone in zones:
        with timezone.override(zone):
            ours += compiled_with(wrapper, declared, values)
            expected += compiled_with(wrapper, declare(build(Param)), values)
    return [(c.sql, c.params) for c in ours], [(c.sql, c.params) for c in expected]


async def locked(declared: Any, **values: Any) -> tuple[str, list[Any], str]:
    """A ``select_for_update()`` query outside, inside and again outside a transaction."""
    outside = await _error_of(declared, values)
    async with async_atomic():
        inside = await declared.alist(**values)
    return outside, inside, await _error_of(declared, values)


async def _error_of(declared: Any, values: Values) -> str:
    try:
        await declared.alist(**values)
    except Exception as exc:
        return type(exc).__name__
    return ""


async def gathered_names(declared: Any, names: list[str]) -> list[str]:
    """The names of the tags `aget()` gives for all ``names`` at the same time."""
    tags = await asyncio.gather(*(declared.aget(name=name) for name in names))
    return [tag.name for tag in tags]


REFUSED: dict[str, Callable[[], QuerySet[Any]]] = {
    "in": lambda: Book.objects.filter(pk__in=Param("pks")),
    "contains": lambda: Book.objects.filter(title__contains=Param("text")),
    "iexact": lambda: Book.objects.filter(title__iexact=Param("text")),
    "boolean": lambda: Book.objects.filter(published=Param("published")),
    "json": lambda: Book.objects.filter(metadata=Param("metadata")),
    "json-key": lambda: Book.objects.filter(metadata__key=Param("value")),
    "transform": lambda: Book.objects.filter(published_at__year=Param("year")),
    "aggregate": lambda: Author.objects.annotate(n=Count("books")).filter(n__gt=Param("n")),
    "expression": lambda: Book.objects.filter(pages__gt=Greatest("author", Param("pages"))),
    "function": lambda: Book.objects.filter(title=Lower(Param("title"))),
}
_PAGES_OF_A_BOOK: Any = F("pages")


REFUSED_AS_AN_EXPRESSION: dict[str, Callable[[], QuerySet[Any]]] = {
    "exact": lambda: Book.objects.filter(Exact(_PAGES_OF_A_BOOK, Param("pages"))),
    "gte": lambda: Book.objects.filter(GreaterThanOrEqual(_PAGES_OF_A_BOOK, Param("pages"))),
    "keywords": lambda: Book.objects.filter(LessThan(lhs=_PAGES_OF_A_BOOK, rhs=Param("pages"))),
    "in-a-q": lambda: Book.objects.filter(
        Q(pk=1) | Q(Exact(_PAGES_OF_A_BOOK, Param("pages"))),
    ),
}
_WHEN = Case(When(pk=Param("pk"), then=1), default=2)
REFUSED_ELSEWHERE: dict[str, Callable[[], QuerySet[Any]]] = {
    "annotation": lambda: Book.objects.annotate(given=Param("given")),
    "comparison-as-an-annotation": lambda: Book.objects.annotate(
        long=Exact(_PAGES_OF_A_BOOK, Param("pages"))
    ).filter(long=True),
    "ordering": lambda: Book.objects.order_by(_WHEN),
    "ordering-by-a-negation": lambda: Book.objects.order_by(
        Case(When(~Q(pk=Param("pk")), then=1), default=2).desc()
    ),
    "subquery": lambda: Author.objects.filter(
        Exists(Book.objects.filter(author=OuterRef("pk"), pages__gt=Param("pages")))
    ),
    "annotation-of-a-subquery": lambda: Author.objects.filter(
        pk__in=Book.objects.annotate(given=Param("given")).values("given")
    ),
    "exclude-many": lambda: Author.objects.exclude(books__pages=Param("pages")),
    "union": lambda: Tag.objects.filter(pk=1).union(Tag.objects.filter(pk=Param("pk"))),
    "prefetch": lambda: Author.objects.prefetch_related(
        Prefetch("books", Book.objects.filter(pages=Param("pages")))
    ),
    "generic-prefetch": lambda: Comment.objects.prefetch_related(
        GenericPrefetch("target", [Book.objects.filter(pages=Param("pages"))])
    ),
    "prefetch-of-a-prefetch": lambda: Author.objects.prefetch_related(
        "books",
        Prefetch(
            "books__tags",
            Tag.objects.prefetch_related(Prefetch("books", Book.objects.order_by(_WHEN))),
        ),
    ),
}
# Found only when the query is compiled.
REFUSED_LATER: dict[str, Callable[[], QuerySet[Any]]] = {
    "a-part-of-a-composite-key": lambda: BookEdition.objects.filter(pk=(1, Param("number"))),
    "extra": lambda: Book.objects.extra(where=["pages > %s"], params=[Param("pages")]),
}


class EmptyIsNull(models.CharField):
    """A field that stores an empty text as NULL."""

    def get_prep_value(self, value: Any) -> Any:
        return super().get_prep_value(value) or None


class WritesItsColumn(models.CharField):
    """A field that writes the SQL of its column in the SELECT itself."""

    def select_format(self, compiler: Any, sql: str, params: Any) -> tuple[str, Any]:
        return f"LOWER({sql})", params


class ReadsConnection(models.CharField):
    """A field that reads the connection of the alias itself, as a database-specific field may."""

    def get_db_prep_value(self, value: Any, connection: Any, prepared: bool = False) -> Any:
        assert connections[ALIAS] is connection
        return super().get_db_prep_value(value, connection, prepared)

    def get_prep_value(self, value: Any) -> Any:
        PREPARED_WITH.append(connections[ALIAS])
        return super().get_prep_value(value)


PREPARED_WITH: list[Any] = []


TENANT: ContextVar[str] = ContextVar("tenant", default="none")


class ForTheTenant(models.CharField):
    """A field that prepares its values for the tenant of the request."""

    def get_db_prep_value(self, value: Any, connection: Any, prepared: bool = False) -> Any:
        return f"{TENANT.get()}:{super().get_db_prep_value(value, connection, prepared)}"


class WritesForTheTenant(models.CharField):
    """A field that writes the SQL of what is selected as it for the tenant of the request."""

    def select_format(self, compiler: Any, sql: str, params: Any) -> tuple[str, Any]:
        return f"decrypt({sql}, %s)", (*params, TENANT.get())


class PreparesForTheTenant(models.CharField):
    """The same with the method Django's documentation tells a field to override."""

    def get_prep_value(self, value: Any) -> Any:
        return f"{TENANT.get()}:{super().get_prep_value(value)}"


class TypeForTheTenant(models.CharField):
    """A field with another type for each tenant."""

    def cast_db_type(self, connection: Any) -> str:
        return TENANT.get()


class TwoParameters(Exact):
    """A comparison of the project that has the name of one of Django's."""


class OwnComparison(models.CharField):
    class_lookups: ClassVar[dict[str, Any]] = {"exact": TwoParameters}


class Label(models.Model):
    empty_is_null = EmptyIsNull(max_length=10, null=True)
    writes_its_column = WritesItsColumn(max_length=10)
    own_comparison = OwnComparison(max_length=10)
    reads_connection = ReadsConnection(max_length=10)
    for_the_tenant = ForTheTenant(max_length=10, unique=True)

    class Meta:
        app_label = "declared_tests"

    def __str__(self) -> str:
        return self.writes_its_column


class JoinsForTheTenant(models.ForeignObject):
    """A relation to the row of the tenant, with nothing but Django's classes in its condition."""

    requires_unique_target = False

    def get_extra_restriction(self, alias: Any, related_alias: Any) -> Any:
        tenant = Translated._meta.get_field("tenant")
        children: Any = [Exact(tenant.get_col(alias), TENANT.get())]
        return WhereNode(children)


class Translated(models.Model):
    label_id = models.IntegerField()
    tenant = models.CharField(max_length=10)

    class Meta:
        app_label = "declared_tests"

    def __str__(self) -> str:
        return self.tenant


class HasTranslation(models.Model):
    current = JoinsForTheTenant(
        Translated,
        models.CASCADE,
        from_fields=["id"],
        to_fields=["label_id"],
        related_name="labels",
    )

    class Meta:
        app_label = "declared_tests"

    def __str__(self) -> str:
        return str(self.pk)


class Keyed(models.Model):
    key = ForTheTenant(max_length=10, primary_key=True)

    class Meta:
        app_label = "declared_tests"

    def __str__(self) -> str:
        return self.key


class KeyedChild(Keyed):
    """Its key is Django's one-to-one field, which points to one of the project."""

    class Meta:
        app_label = "declared_tests"


class OfAChild(models.Model):
    child = models.ForeignKey(KeyedChild, models.CASCADE)

    class Meta:
        app_label = "declared_tests"

    def __str__(self) -> str:
        return str(self.pk)


def _registry_with_an_app() -> Apps:
    """A registry that lists its models: without an app config a model does not see the relations to it."""
    registry = Apps()
    config = AppConfig("declared_owners", sys.modules[__name__])
    config.apps = registry
    config.models = registry.all_models["declared_owners"]
    registry.app_configs["declared_owners"] = config
    return registry


_owners = _registry_with_an_app()


class Owner(models.Model):
    class Meta:
        app_label = "declared_owners"
        apps = _owners

    def __str__(self) -> str:
        return str(self.pk)


class Owned(models.Model):
    """Django's relations to `Owner`, which are compared with this key from the other side."""

    key = ForTheTenant(max_length=10, primary_key=True)
    owner = models.ForeignKey(Owner, models.CASCADE, related_name="items")
    only_owner = models.OneToOneField(Owner, models.CASCADE, related_name="single")

    class Meta:
        app_label = "declared_owners"
        apps = _owners

    def __str__(self) -> str:
        return self.key


class CompilerForTheTenant(SQLCompiler):
    def as_sql(self, *args: Any, **kwargs: Any) -> Any:
        sql, given = super().as_sql(*args, **kwargs)
        return f"/* {TENANT.get()} */ {sql}", given


class QueryForTheTenant(SqlQuery):
    """The way packages for common table expressions change the SQL."""

    def get_compiler(
        self, using: Any = None, connection: Any = None, elide_empty: bool = True
    ) -> Any:
        compiler: Any = CompilerForTheTenant
        return compiler(self, connection or connections[using], using, elide_empty)


class RestrictsToTheTenant(SqlQuery):
    """A query class of the project with Django's compiler."""

    def get_compiler(
        self, using: Any = None, connection: Any = None, elide_empty: bool = True
    ) -> Any:
        self.add_extra(None, None, ["%s = 'one'"], [TENANT.get()], None, None)
        django_s: Any = super().get_compiler
        return django_s(using, connection, elide_empty)


class Generated(models.Model):
    name = models.CharField(max_length=10)
    copied = models.GeneratedField(
        expression=F("name"), output_field=ForTheTenant(max_length=10), db_persist=True
    )

    class Meta:
        app_label = "declared_tests"

    def __str__(self) -> str:
        return self.name


class OwnEncoder(json.JSONEncoder):
    """What it writes may depend on anything."""


class WithJson(models.Model):
    data = models.JSONField(encoder=OwnEncoder)

    class Meta:
        app_label = "declared_tests"

    def __str__(self) -> str:
        return str(self.pk)


class Tagged(models.Model):
    label = models.ForeignKey(Label, models.CASCADE, to_field="for_the_tenant")

    class Meta:
        app_label = "declared_tests"

    def __str__(self) -> str:
        return str(self.pk)


# Queries that run code of a project's field while they are compiled.
TENANTS: dict[str, Build] = {
    "constant": lambda v: Label.objects.filter(for_the_tenant="k", pk=v("pk")).values("pk"),
    "constant-in-a-list": lambda v: Label.objects.filter(
        for_the_tenant__in=["k", "l"], pk=v("pk")
    ).values("pk"),
    "constant-of-a-foreign-key": lambda v: Tagged.objects.filter(label="k", pk=v("pk")).values(
        "pk"
    ),
    "value": lambda v: (
        Label.objects.annotate(x=Value("k", output_field=ForTheTenant()))
        .filter(pk=v("pk"))
        .values("x")
    ),
    "function": lambda v: (
        Label.objects.annotate(x=Lower("empty_is_null", output_field=WritesForTheTenant()))
        .filter(pk=v("pk"))
        .values("x")
    ),
    "cast": lambda v: (
        Label.objects.annotate(x=Cast("empty_is_null", TypeForTheTenant()))
        .filter(pk=v("pk"))
        .values("x")
    ),
    "param": lambda v: Label.objects.filter(for_the_tenant=v("pk")).values("pk"),
    "constant-of-a-foreign-key-to-a-child": lambda v: OfAChild.objects.filter(
        child="k", pk=v("pk")
    ).values("pk"),
    "value-prepared-first": lambda v: (
        Label.objects.annotate(x=Value("k", output_field=PreparesForTheTenant()))
        .filter(pk=v("pk"))
        .values("x")
    ),
    "value-in-a-function": lambda v: (
        Label.objects.annotate(
            x=Coalesce(
                "empty_is_null",
                Value("k", output_field=PreparesForTheTenant()),
                output_field=models.CharField(),
            )
        )
        .filter(pk=v("pk"))
        .values("x")
    ),
    "value-in-an-array": lambda v: (
        Label.objects.annotate(x=Value(["k"], output_field=ArrayField(ForTheTenant())))
        .filter(pk=v("pk"))
        .values("x")
    ),
    "join": lambda v: HasTranslation.objects.filter(current__pk=1, pk=v("pk")).values("pk"),
    "select-related": lambda v: HasTranslation.objects.select_related("current").filter(pk=v("pk")),
    "constant-of-a-generated-field": lambda v: Generated.objects.filter(
        copied="k", pk=v("pk")
    ).values("pk"),
    "constant-of-a-backward-relation": lambda v: Owner.objects.filter(items="k", pk=v("pk")).values(
        "pk"
    ),
    "constants-of-a-backward-relation": lambda v: Owner.objects.filter(
        items__in=["k", "l"], pk=v("pk")
    ).values("pk"),
    "constant-of-a-backward-one-to-one": lambda v: Owner.objects.filter(
        single__gt="k", pk=v("pk")
    ).values("pk"),
    "constant-of-a-backward-relation-in-a-case": lambda v: (
        Owner.objects.annotate(x=Case(When(items="k", then=1), default=2))
        .filter(pk=v("pk"))
        .values("x")
    ),
    "ordering": lambda v: (
        Label.objects.order_by(Coalesce("empty_is_null", Value("k", output_field=ForTheTenant())))
        .filter(pk=v("pk"))
        .values("pk")
    ),
    "query": lambda v: QuerySet(Label, RestrictsToTheTenant(Label)).filter(pk=v("pk")).values("pk"),
    "compiler": lambda v: QuerySet(Label, QueryForTheTenant(Label)).filter(pk=v("pk")).values("pk"),
}


# Queries that name a column of a project's field without running its code.
ORDERED: dict[str, Build] = {
    "ascending": lambda v: Keyed.objects.filter(pk=v("pk")).order_by("pk"),
    "descending": lambda v: (
        Label.objects.values("pk").filter(pk=v("pk")).order_by("-for_the_tenant")
    ),
    "nulls-last": lambda v: (
        Label.objects.values("pk")
        .filter(pk=v("pk"))
        .order_by(F("for_the_tenant").asc(nulls_last=True))
    ),
    "along-a-relation": lambda v: Tagged.objects.filter(pk=v("pk")).order_by(
        "label__for_the_tenant"
    ),
}


def compilers_of(name: str, evaluations: int) -> int:
    """How many times a declared query of `ORDERED` is compiled in so many evaluations."""
    wrapper, declared = make_wrapper(ALIAS), declare(ORDERED[name](Param))
    found = [compiled_with(wrapper, declared, {"pk": str(n)}) for n in range(evaluations)]
    return len({id(statement.compiler) for (statement,) in found})


def noted_joins() -> dict[str, bool]:
    """Whether a join is noted: in both directions along a relation of the project, and along Django's."""
    own: Any = HasTranslation._meta.get_field("current")
    django_s: Any = Tagged._meta.get_field("label")
    fields = {"own": own, "own-backwards": own.remote_field, "django-s": django_s}
    return {
        name: params.may_change(Join("joined", "base", "joined", INNER, field, False))
        for name, field in fields.items()
    }


def empty_by_its_ordering() -> QuerySet[Any]:
    """Django finds out that there is no row before it has looked at the filters."""
    never = ExpressionWrapper(Q(pk__in=[]), output_field=BooleanField())
    return Book.objects.order_by(never)


def compiled_by_threads(threads: int, evaluations: int) -> tuple[list[Any], list[Any]]:
    """The parameters of one declared query, new for each round, that ``threads`` threads compile at the same time:
    (what they were, what they should be)."""
    wrapper = make_wrapper(ALIAS)
    rounds = [declare(Book.objects.filter(pk=Param("pk"), pages=7)) for _ in range(evaluations)]

    def compile_all(thread: int) -> list[Any]:
        return [
            query._all.compile({"pk": thread}, ALIAS, autocommit=True).params for query in rounds
        ]

    with (
        mock.patch.object(lifecycle, "compile_wrapper", return_value=wrapper),
        ThreadPoolExecutor(threads) as pool,
    ):
        found = list(pool.map(compile_all, range(1, threads + 1)))
    return found, [[(7, thread)] * evaluations for thread in range(1, threads + 1)]


def for_tenants(wrapper: Any, name: str, tenants: tuple[str, ...]) -> tuple[list[Any], list[Any]]:
    """The SQL and the parameters for each tenant: (one declared query, a new one each time)."""
    build, ours, expected = TENANTS[name], [], []
    declared = declare(build(Param))
    for tenant in tenants:
        token = TENANT.set(tenant)
        ours += compiled_with(wrapper, declared, {"pk": 1})
        expected += compiled_with(wrapper, declare(build(Param)), {"pk": 1})
        TENANT.reset(token)
    return [(c.sql, c.params) for c in ours], [(c.sql, c.params) for c in expected]


class Text(str):
    """A text that can be watched."""

    __slots__ = ("__weakref__",)


def value_is_left(declared: Any, name: str) -> tuple[bool, bool]:
    """Whether a value is referenced while its statement is, and after it, with the collector off."""
    enabled = gc.isenabled()
    gc.disable()
    try:
        value = Text("secret")
        watched = weakref.ref(value)
        statement = compiled_with(make_wrapper(ALIAS), declared, {name: value})
        del value
        while_used = watched() is not None
        del statement
        return while_used, watched() is not None
    finally:
        if enabled:
            gc.enable()


REFUSED["comparison-of-the-project"] = lambda: Label.objects.filter(own_comparison=Param("own"))


def bound(sql: str, positions: tuple[int, ...]) -> tuple[Any, ...] | None:
    """The parameters ``(1, 2, 3)`` with a 9 in ``positions``, for a filter that compiled to ``sql``."""
    wrapper = make_wrapper(ALIAS)
    queryset = Book.objects.filter(pages=1)
    compiler = queryset.query.get_compiler(connection=wrapper)
    slot = params.Slot("pages", Exact, queryset.query.where.children[0].lhs, sql, positions)
    return params.bind((slot,), (1, 2, 3), {"pages": 9}, compiler, wrapper)


def compilers_left(declared: Any, *values: Values) -> int:
    """How many of the compilers of statements that were thrown away wait for the garbage collector."""
    enabled = gc.isenabled()
    gc.collect()
    gc.disable()
    try:
        left = [
            weakref.ref(c.compiler) for c in compiled_with(make_wrapper(ALIAS), declared, *values)
        ]
        return sum(reference() is not None for reference in left)
    finally:
        if enabled:
            gc.enable()


def compilers_left_after_errors(declared: Any, values: Values, times: int) -> tuple[int, int]:
    """How many compilers there were for compilations that raise, and how many wait for the garbage collector."""
    seen: list[Any] = []
    get_compiler = SqlQuery.get_compiler

    def watched(query: Any, *args: Any, **kwargs: Any) -> Any:
        compiler = get_compiler(query, *args, **kwargs)
        seen.append(weakref.ref(compiler))
        return compiler

    enabled = gc.isenabled()
    gc.collect()
    gc.disable()
    try:
        with mock.patch.object(SqlQuery, "get_compiler", watched):
            for _ in range(times):
                with contextlib.suppress(TransactionManagementError):
                    compiled_with(make_wrapper(ALIAS), declared, values)
        return len(seen), sum(reference() is not None for reference in seen)
    finally:
        if enabled:
            gc.enable()


def compiled_with(
    wrapper: Any, declared: Any, *values: Values, autocommit: bool = True, method: str = "_all"
) -> Any:
    """The statement of ``declared.alist()`` (or another method) for each of ``values`` with ``wrapper``."""
    with mock.patch.object(lifecycle, "compile_wrapper", return_value=wrapper):
        return [
            getattr(declared, method).compile(given, ALIAS, autocommit=autocommit)
            for given in values
        ]

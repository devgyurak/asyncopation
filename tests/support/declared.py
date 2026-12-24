"""Declared queries against the QuerySet with the values in it: the sync ORM's rows and Django's SQL (#121)."""

from __future__ import annotations

import asyncio
import datetime as dt
import gc
import weakref
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, ClassVar
from unittest import mock

from django.db import connections, models
from django.db.models import (
    Count,
    Exists,
    F,
    FilteredRelation,
    Func,
    OuterRef,
    Prefetch,
    Q,
    QuerySet,
    Value,
    Window,
)
from django.db.models.functions import Greatest, Lower, RowNumber, TruncDate
from django.db.models.lookups import Exact
from django.utils import timezone

from asyncopation import Param, aq, async_atomic, declare
from asyncopation._django import params
from asyncopation.connection import lifecycle
from asyncopation.engine.compiled import compile_query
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
from tests.support.alist_cases import ALIAS
from tests.support.compile_wrappers import make_wrapper
from tests.support.read_api import SYNC_NAMES, Reading, async_reading, sync_reading
from tests.support.seeded import in_sync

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
        ({"email": "author-0@example.com"}, {"email": "author-1@example.com"}, {"email": ""}),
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


async def zoo_query(field: str) -> Query:
    """``field`` compared with the values the seeded rows have for it, and with each other lookup."""

    def values() -> list[Any]:
        rows = FieldZoo.objects.order_by("pk").values_list(field, flat=True)
        return [value for value in rows if value is not None]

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


def _has_rows(value: Any) -> bool:
    # A list is read as ("list", (its rows,)); one object as (its model, its fields, ...).
    return value is not None and value[0] != "NoneType" and value != ("list", ())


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
# Found only when the query is compiled.
REFUSED_LATER: dict[str, Callable[[], QuerySet[Any]]] = {
    "annotation": lambda: Book.objects.annotate(given=Param("given")),
    "subquery": lambda: Author.objects.filter(
        Exists(Book.objects.filter(author=OuterRef("pk"), pages__gt=Param("pages")))
    ),
    "exclude-many": lambda: Author.objects.exclude(books__pages=Param("pages")),
    "a-part-of-a-composite-key": lambda: BookEdition.objects.filter(pk=(1, Param("number"))),
    "extra": lambda: Book.objects.extra(where=["pages > %s"], params=[Param("pages")]),
    "union": lambda: Tag.objects.filter(pk=1).union(Tag.objects.filter(pk=Param("pk"))),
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


class TwoParameters(Exact):
    """A comparison of the project that has the name of one of Django's."""


class OwnComparison(models.CharField):
    class_lookups: ClassVar[dict[str, Any]] = {"exact": TwoParameters}


class Label(models.Model):
    empty_is_null = EmptyIsNull(max_length=10, null=True)
    writes_its_column = WritesItsColumn(max_length=10)
    own_comparison = OwnComparison(max_length=10)
    reads_connection = ReadsConnection(max_length=10)

    class Meta:
        app_label = "declared_tests"

    def __str__(self) -> str:
        return self.writes_its_column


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


def compiled_with(
    wrapper: Any, declared: Any, *values: Values, autocommit: bool = True, method: str = "_all"
) -> Any:
    """The statement of ``declared.alist()`` (or another method) for each of ``values`` with ``wrapper``."""
    with mock.patch.object(lifecycle, "compile_wrapper", return_value=wrapper):
        return [
            getattr(declared, method).compile(given, ALIAS, autocommit=autocommit)
            for given in values
        ]

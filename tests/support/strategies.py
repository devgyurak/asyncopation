"""Hypothesis strategies that generate QuerySets over the catalog models.

Every generated QuerySet ends its ordering with `pk`, so ties never make the row order depend
on the query plan. Annotations are picked by name from `ANNOTATIONS` (fresh expressions per
build) and may appear in the ordering.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Literal

from django.core.exceptions import FieldError
from django.db.models import (
    Avg,
    Case,
    CharField,
    Count,
    Expression,
    F,
    Q,
    QuerySet,
    Sum,
    Value,
    When,
)
from django.db.models.fields.json import KT
from django.db.models.functions import Cast, Coalesce, Length, Lower, TruncDate, TruncMonth
from django.db.models.query import (
    FlatValuesListIterable,
    NamedValuesListIterable,
    ValuesIterable,
    ValuesListIterable,
)
from hypothesis import find
from hypothesis import strategies as st

from harness.catalog.models import (
    Author,
    AuthorProfile,
    Book,
    BookEdition,
    Category,
    Comment,
    FieldZoo,
    Passport,
    Place,
    Restaurant,
    Review,
)
from harness.settings import VENDOR
from tests.support.differential import error_name
from tests.support.unions import union_part

_FILTERS: dict[str, st.SearchStrategy[Any]] = {
    "published": st.booleans(),
    "pages__gte": st.integers(0, 1300),
    "pages__lt": st.integers(0, 1300),
    "price__lte": st.decimals(min_value=Decimal("1.00"), max_value=Decimal("1000.00"), places=2),
    "title__startswith": st.sampled_from(["book-1", "book-2", "book-9", "nope"]),
    "author__name": st.sampled_from(["author-0", "author-3", "author-7", "missing"]),
    "author__publisher__country": st.sampled_from(["KR", "US", "FR", "JP"]),
    "published_at__isnull": st.booleans(),
    "tags__name": st.sampled_from(["tag-0", "tag-5", "tag-9"]),
    "author__profile__isnull": st.booleans(),
    # Reverse FK join: duplicate rows are identical, so a window stays deterministic. The seed
    # leaves `released` NULL for every fifth book, so both values select rows.
    "editions__released__isnull": st.booleans(),
}
_ORDERINGS = ["pk", "-pk", "title", "-pages", "price", "author__name", "-published_at"]
_SELECT_RELATED = ["author", "author__publisher", "author__profile"]

# only()/defer() candidates: Book's concrete fields and, per select_related path, fields of the
# related model (a field path implies the traversed relations are loaded).
_BOOK_FIELDS = ["title", "price", "pages", "published", "published_at", "metadata"]
_RELATED_FIELDS = {
    "author": ["author__name", "author__email"],
    "author__publisher": ["author__publisher__country"],
    "author__profile": ["author__profile__bio"],
}
_INVALID_ONE_IN = 20  # one deferral in this many may break a select_related traversal
type Deferred = tuple[Literal["only", "defer"], tuple[str, ...]]
# values() / values_list() / values_list(flat=True) / values_list(named=True) over these fields (and
# the spec's annotations). `projected_specs` replaces only()/defer() (Django ignores them for rows
# that are not model instances, so combining them would test nothing); `read_queryset_specs` keeps
# them and applies the projection after them (Django rejects the reverse order).
type Combinator = Literal["union", "intersection", "difference"]
_COMBINATORS: list[Combinator] = ["union", "intersection", "difference"]
_COMBINED_PK_LIMIT = 60  # the operand keeps the books up to this pk (the seed has ~100)
type ProjectionKind = Literal["values", "values_list", "flat", "named"]
_PROJECTION_KINDS: list[ProjectionKind] = ["values", "values_list", "flat", "named"]
type Projection = tuple[ProjectionKind, tuple[str, ...]]
_PROJECTION_FIELDS = [
    "title",
    "pages",
    "price",
    "published",
    "author",
    "author__name",
    "tags__name",
    "pk",
]
_EXTRA_SELECT = {
    "extra_pages": "catalog_book.pages + 1"
}  # raw SQL, unquoted: valid on every backend

# Aggregates use relations the seed populates: every author has books (never NULL), books have
# 0-3 tags (NULL and non-NULL mixed, so NULL ordering is exercised). Combining aggregates over
# two multi-valued relations (tags and author__books) multiplies rows and inflates the values;
# that is intended - both sides of a differential run the same SQL.
# `BookEdition` has a composite primary key, so `Count("editions", distinct=True)` raises
# ValueError in Django; only the plain count is used (it counts the first key column). Every book
# has 1-3 editions (seed), and an `editions__*` filter applied before the annotation shares its
# join, so the count then covers only the editions that passed the filter.
ANNOTATIONS: dict[str, Callable[[], Expression | F]] = {
    "n_tags": lambda: Count("tags", distinct=True),
    "n_editions": lambda: Count("editions"),
    "tag_id_sum": lambda: Sum("tags__id"),
    "tag_id_sum_or_zero": lambda: Coalesce(Sum("tags__id"), Value(0)),
    "author_pages": lambda: Sum("author__books__pages"),
    "author_avg_price": lambda: Avg("author__books__price"),
    "double_pages": lambda: F("pages") * 2,
    "length": lambda: Case(
        When(Q(pages__gte=500), then=Value("long")),
        When(Q(pages__gte=200), then=Value("medium")),
        default=Value("short"),
    ),
}

_WITH_A_VALUE = frozenset({"double_pages", "length"})


def _needs_pages_in_the_group(annotations: tuple[str, ...]) -> bool:
    """Oracle refuses `COUNT(DISTINCT ...)` beside an expression with a value over a column that is not in the GROUP BY by itself
    (ORA-00979, in Django as well), although the expression is; a plain `COUNT` works. `only()` and `defer()` can leave `pages` out."""
    chosen = set(annotations)
    return VENDOR == "oracle" and "n_tags" in chosen and bool(chosen & _WITH_A_VALUE)


# Expressions projected by `expression_projection_specs` (fresh per build): arithmetic, casts, date
# truncation of a nullable column, a function over a join and a JSON key as text. The names are
# the values() keyword arguments; values_list() passes the expressions positionally (Django then
# names the row fields after `default_alias` or the class).
PROJECTION_EXPRESSIONS: dict[str, Callable[[], Expression | F]] = {
    "double_price": lambda: F("price") * 2,
    "pages_text": lambda: Cast("pages", output_field=CharField()),
    "published_day": lambda: TruncDate("published_at"),
    "published_month": lambda: TruncMonth("published_at"),
    "lower_title": lambda: Lower("title"),
    "author_name_length": lambda: Length("author__name"),
    "edition_text": lambda: KT("metadata__edition"),
}


@dataclass(frozen=True)
class QuerySetSpec:
    filters: tuple[tuple[str, Any], ...]
    excludes: tuple[tuple[str, Any], ...]
    order_by: tuple[str, ...]
    select_related: tuple[str, ...]
    window: tuple[int, int] | None
    annotations: tuple[str, ...] = ()  # names from ANNOTATIONS, sorted
    deferred: Deferred | None = None  # either only() or defer(), never both
    # The dimensions below are drawn by `read_queryset_specs()` only: `queryset_specs()` leaves
    # them off, so the alist/snapshot properties keep their shape.
    distinct: bool = False
    extra: bool = False  # `extra(select={"extra_pages": "pages + 1"})`
    projection: Projection | None = None  # set by `projected_specs` / `read_queryset_specs`
    none: bool = False  # `.none()` as the last step
    combinator: Combinator | None = None  # the shaped QuerySet combined with a pk range of itself


def _lookups(
    max_size: int, filters: dict[str, st.SearchStrategy[Any]] = _FILTERS
) -> st.SearchStrategy[tuple[tuple[str, Any], ...]]:
    keys = st.lists(st.sampled_from(sorted(filters)), max_size=max_size, unique=True)
    return keys.flatmap(lambda ks: st.tuples(*(st.tuples(st.just(k), filters[k]) for k in ks)))


@st.composite
def _window(draw: st.DrawFn) -> tuple[int, int]:
    start = draw(st.integers(0, 30))
    return start, start + draw(st.integers(0, 30))


@st.composite
def _window_below(draw: st.DrawFn, count: int) -> tuple[int, int]:
    """A window that starts on a row of a table of `count` rows (so it is rarely empty)."""
    start = draw(st.integers(0, count - 1))
    return start, start + draw(st.integers(0, count))


def _orderings(annotations: tuple[str, ...]) -> st.SearchStrategy[tuple[str, ...]]:
    choices = _ORDERINGS + [f"{sign}{name}" for name in annotations for sign in ("", "-")]
    return st.lists(st.sampled_from(choices), max_size=2, unique=True).map(tuple)


@st.composite
def _deferrals(draw: st.DrawFn, select_related: tuple[str, ...]) -> Deferred:
    """An only()/defer() call that is valid for `select_related`, except one time in 20.

    Django rejects (FieldError, at compile time) a relation that is both deferred and traversed by
    select_related: defer() naming the FK without any of its fields, or only() that never reaches
    a traversed relation. Both sides of a differential run must raise the same exception, so one
    deferral in 20 (when select_related is not empty) is built to break the rule.
    """
    broken = bool(select_related) and draw(st.integers(0, _INVALID_ONE_IN - 1)) == 0
    related = [f for path in select_related for f in _RELATED_FIELDS[path]]
    # A broken defer() names no field under a traversed FK: with one, deferring the FK stays valid.
    candidates = _BOOK_FIELDS if broken else _BOOK_FIELDS + related
    optional = draw(st.lists(st.sampled_from(candidates), max_size=3, unique=True, min_size=1))
    if draw(st.booleans()):
        extra = list(select_related) if broken else []
        return "defer", tuple(sorted({*optional, *extra}))
    required = [] if broken else [draw(st.sampled_from(_RELATED_FIELDS[p])) for p in select_related]
    return "only", tuple(sorted({*optional, *required}))


@st.composite
def queryset_specs(draw: st.DrawFn) -> QuerySetSpec:
    annotations = tuple(
        sorted(draw(st.lists(st.sampled_from(sorted(ANNOTATIONS)), max_size=2, unique=True)))
    )
    select_related = draw(
        st.lists(st.sampled_from(_SELECT_RELATED), max_size=2, unique=True).map(tuple)
    )
    return QuerySetSpec(
        filters=draw(_lookups(3)),
        excludes=draw(_lookups(1)),
        order_by=draw(_orderings(annotations)),
        select_related=select_related,
        window=draw(st.none() | _window()),
        annotations=annotations,
        deferred=None
        if _needs_pages_in_the_group(annotations)
        else draw(st.none() | _deferrals(select_related)),
    )


def _tie_broken(order_by: tuple[str, ...], projection: Projection | None) -> tuple[str, ...]:
    """`tags__name` multiplies a book's row by its tags, and `pk` alone cannot order those rows: a
    tie-break on the projected tag name makes the order total (equal rows are then identical)."""
    fields = () if projection is None else projection[1]
    return (*order_by, "tags__name") if "tags__name" in fields else order_by


@st.composite
def _projections(draw: st.DrawFn, annotations: tuple[str, ...]) -> Projection:
    kind: ProjectionKind = draw(st.sampled_from(_PROJECTION_KINDS))
    size = 1 if kind == "flat" else draw(st.integers(1, 3))
    candidates = [*_PROJECTION_FIELDS, *annotations]
    fields = draw(st.lists(st.sampled_from(candidates), min_size=size, max_size=size, unique=True))
    return kind, tuple(fields)


@st.composite
def projected_specs(draw: st.DrawFn) -> QuerySetSpec:
    """Generated specs that end in values(), values_list(), flat or named rows (no deferral)."""
    spec = draw(queryset_specs())
    projection = draw(_projections(spec.annotations))
    order_by = _tie_broken(spec.order_by, projection)
    return replace(spec, deferred=None, projection=projection, order_by=order_by)


@dataclass(frozen=True)
class ExpressionProjectionSpec:
    """A `queryset_specs()` shape (without deferral) projected onto fields and expressions."""

    base: QuerySetSpec
    kind: ProjectionKind
    fields: tuple[str, ...]
    expressions: tuple[str, ...]  # names from PROJECTION_EXPRESSIONS


@st.composite
def expression_projection_specs(draw: st.DrawFn) -> ExpressionProjectionSpec:
    """values() / values_list() / flat / named rows with at least one expression; a `flat` row is
    exactly one expression (a flat field is `projected_specs`' job)."""
    base = draw(queryset_specs())
    kind = draw(st.sampled_from(_PROJECTION_KINDS))
    names = sorted(PROJECTION_EXPRESSIONS)
    flat = kind == "flat"
    expressions = draw(
        st.lists(st.sampled_from(names), min_size=1, max_size=1 if flat else 2, unique=True)
    )
    candidates = [*_PROJECTION_FIELDS, *base.annotations]
    fields = (
        () if flat else tuple(draw(st.lists(st.sampled_from(candidates), max_size=2, unique=True)))
    )
    order_by = _tie_broken(base.order_by, ("values", fields))
    return ExpressionProjectionSpec(
        replace(base, deferred=None, order_by=order_by), kind, fields, tuple(expressions)
    )


def build_expression_projection(spec: ExpressionProjectionSpec) -> QuerySet[Any]:
    qs = _shaped_queryset(spec.base)
    return project(qs, (spec.kind, spec.fields), spec.expressions)


# FieldZoo projections: every column (one row per edge value of each type, `harness/seed.py`), two
# JSON key transforms (NULL unless the row holds the nested object) and pk. Orderings use columns
# that compare the same everywhere; `pk` always breaks ties.
ZOO_FIELDS = [
    "pk", "char", "text", "small", "integer", "big", "positive", "floating", "decimal", "boolean",
    "nullable_boolean", "date", "datetime", "time", "duration", "uuid", "json", "binary", "slug",
    "ip", "nullable_char",
]  # fmt: skip
ZOO_KEY_TRANSFORMS = ["json__nested", "json__nested__list__0"]
_ZOO_ORDERINGS = ["char", "-big", "decimal", "-datetime", "duration", "uuid", "-floating"]
_ZOO_FILTERS: dict[str, st.SearchStrategy[Any]] = {
    "boolean": st.booleans(),
    "nullable_char__isnull": st.booleans(),
    "integer__gte": st.sampled_from([-(2**31), 0, 1]),
}


@dataclass(frozen=True)
class ZooProjectionSpec:
    filters: tuple[tuple[str, Any], ...]
    order_by: tuple[str, ...]
    projection: Projection


@st.composite
def zoo_projection_specs(draw: st.DrawFn) -> ZooProjectionSpec:
    """values() / values_list() / flat / named rows over FieldZoo (every column type)."""
    kind = draw(st.sampled_from(_PROJECTION_KINDS))
    size = 1 if kind == "flat" else draw(st.integers(1, 4))
    candidates = [*ZOO_FIELDS, *ZOO_KEY_TRANSFORMS]
    fields = draw(st.lists(st.sampled_from(candidates), min_size=size, max_size=size, unique=True))
    return ZooProjectionSpec(
        filters=draw(_lookups(2, _ZOO_FILTERS)),
        order_by=tuple(draw(st.lists(st.sampled_from(_ZOO_ORDERINGS), max_size=2, unique=True))),
        projection=(kind, tuple(fields)),
    )


def build_zoo_queryset(spec: ZooProjectionSpec) -> QuerySet[Any]:
    qs = FieldZoo.objects.filter(**dict(spec.filters)).order_by(*spec.order_by, "pk")
    return project(qs, spec.projection)


# select_related from other root models (#12): forward FKs, nullable FKs, reverse one-to-ones
# (`Author.profile`, the multi-table child `Place.restaurant`), the self-referential
# `Category.parent` chain, the parent link and the inherited FK of `Restaurant`, the
# composite-pk `BookEdition`, the generic `Comment.content_type` and the constraint-less
# `Review.book`, whose dangling keys drop their rows from the INNER JOIN, and `Passport.author`, a
# one-to-one to the author's email (a non-pk `to_field`). Orderings use the root's
# own columns; `pk` always breaks ties.
type RootName = Literal[
    "Author",
    "AuthorProfile",
    "BookEdition",
    "Category",
    "Comment",
    "Passport",
    "Place",
    "Restaurant",
    "Review",
]
ROOTS: dict[RootName, tuple[type[Any], tuple[str, ...], tuple[str, ...]]] = {
    # model, select_related paths, orderings
    "Author": (Author, ("publisher", "profile"), ("name", "-birth_date")),
    "AuthorProfile": (
        AuthorProfile,
        ("author", "author__publisher"),
        ("bio", "-author__name"),
    ),
    "BookEdition": (
        BookEdition,
        ("book", "book__author", "book__author__publisher", "book__author__profile"),
        ("-released", "isbn"),
    ),
    "Category": (Category, ("parent", "parent__parent"), ("name", "-parent__name")),
    # Oracle does not order by an NCLOB.
    "Comment": (
        Comment,
        ("content_type",),
        ("-object_id", "created_at" if VENDOR == "oracle" else "body"),
    ),
    "Place": (Place, ("owner", "restaurant", "owner__publisher"), ("name", "-owner__name")),
    "Restaurant": (
        Restaurant,
        ("owner", "place_ptr", "owner__profile"),
        ("-seats", "serves_pizza"),
    ),
    "Review": (Review, ("book", "book__author"), ("-rating", "book__title")),
    "Passport": (Passport, ("author", "author__publisher"), ("number", "-author__name")),
}


@dataclass(frozen=True)
class RootedSelectSpec:
    root: RootName
    select_related: tuple[str, ...]
    order_by: tuple[str, ...]
    window: tuple[int, int] | None


@st.composite
def rooted_select_related_specs(draw: st.DrawFn) -> RootedSelectSpec:
    """select_related over a root model other than Book, with an ordering and maybe a window that
    starts on one of the root's seeded rows."""
    root = draw(st.sampled_from(sorted(ROOTS)))
    _model, paths, orderings = ROOTS[root]
    return RootedSelectSpec(
        root=root,
        select_related=tuple(draw(st.lists(st.sampled_from(paths), max_size=2, unique=True))),
        order_by=tuple(draw(st.lists(st.sampled_from(orderings), max_size=2, unique=True))),
        window=draw(st.none() | _window_below(root_row_count(root))),
    )


def window_start(spec: RootedSelectSpec) -> int:
    """The first row of the spec's window (a spec without one is a programming error here)."""
    if spec.window is None:
        raise ValueError("the spec has no window")
    return spec.window[0]


def root_row_count(root: RootName) -> int:
    """How many rows the seed gives the root model."""
    from harness.seed import EXPECTED_COUNTS

    return EXPECTED_COUNTS[root]


def build_rooted_queryset(spec: RootedSelectSpec) -> QuerySet[Any]:
    model = ROOTS[spec.root][0]
    qs = model._default_manager.order_by(*spec.order_by, "pk")
    if spec.select_related:
        qs = qs.select_related(*spec.select_related)
    return qs if spec.window is None else qs[spec.window[0] : spec.window[1]]


@st.composite
def read_queryset_specs(draw: st.DrawFn) -> QuerySetSpec:
    """`queryset_specs()` plus distinct, extra(), projections and none() (union-free): what
    `aget`, `afirst`, `acount` and `aexists` must answer like the sync ORM. A combinator combines
    the shaped QuerySet with the same shape over the books up to a pk (the same columns, since only
    the filters differ; the operand is unordered, as backends without ordered operands require).
    A combined QuerySet is ordered only by columns it selects (`ordered_by_selected_columns`).

    A projection is applied after only()/defer() and an `extra` ordering is only added when the
    rows keep their extra select.
    """
    base = draw(queryset_specs())
    projection = draw(st.none() | _projections(base.annotations))
    extra = draw(st.booleans())
    order_by = base.order_by
    if extra and projection is None and draw(st.booleans()):
        order_by = ("extra_pages", *order_by)
    combinator = draw(st.none() | st.sampled_from(_COMBINATORS))
    spec = replace(
        base,
        order_by=_tie_broken(order_by, projection),
        distinct=draw(st.booleans()),
        extra=extra,
        projection=projection,
        none=draw(st.integers(0, 9)) == 0,
        combinator=combinator,
    )
    return spec if combinator is None else ordered_by_selected_columns(spec)


_INSTANCE_COLUMNS = frozenset({"pk", "title", "pages", "price", "published_at"})


def _selected_names(spec: QuerySetSpec) -> frozenset[str]:
    """The names an ORDER BY of a combined QuerySet may use: the selected columns and annotations
    (a compound statement orders only by its own result columns)."""
    if spec.projection:
        return frozenset(spec.projection[1])
    names = _INSTANCE_COLUMNS
    if spec.deferred:
        mode, fields = spec.deferred
        names = names & {*fields, "pk"} if mode == "only" else names - set(fields)
    return names | set(spec.annotations)


def ordered_by_selected_columns(spec: QuerySetSpec) -> QuerySetSpec:
    """A combinator spec ordered only by columns it selects: any other term makes the database
    refuse the compound statement on both sides, which compares nothing. `pk` is the tie-break
    `build_queryset` always appends, so a projection without it gets it (`flat` becomes a plain
    `values_list`)."""
    projection = spec.projection
    if projection and "pk" not in projection[1]:
        kind = "values_list" if projection[0] == "flat" else projection[0]
        projection = (kind, (*projection[1], "pk"))
    spec = replace(spec, projection=projection)
    selected = _selected_names(spec)
    kept = tuple(term for term in spec.order_by if term.lstrip("-") in selected)
    return replace(spec, order_by=kept)


def combined_read_queryset_specs() -> st.SearchStrategy[QuerySetSpec]:
    """`read_queryset_specs()` that use a combinator."""
    return read_queryset_specs().filter(lambda spec: spec.combinator is not None)


def counts_no_column(spec: QuerySetSpec) -> bool:
    """Whether `count()` asks for a subquery without a column. Django leaves the aggregates of the rows out of the subquery
    it counts, and when the rows have nothing else it writes `SELECT FROM ...`: only PostgreSQL takes that."""
    if spec.projection is None or spec.distinct or spec.combinator or spec.none:
        return False
    return all(
        name in ANNOTATIONS and getattr(ANNOTATIONS[name](), "contains_aggregate", False)
        for name in spec.projection[1]
    )


def counted_queryset_specs() -> st.SearchStrategy[QuerySetSpec]:
    """`read_queryset_specs()` that `count()` can count on this database."""
    return read_queryset_specs().filter(
        lambda spec: VENDOR == "postgresql" or not counts_no_column(spec)
    )


def get_queryset_specs() -> st.SearchStrategy[QuerySetSpec]:
    """`read_queryset_specs()` without a window or a combinator: `get()` filters, and Django refuses
    to filter a sliced or a combined QuerySet (`TypeError`, `NotSupportedError`), which would leave
    most examples as the same error on both sides (a combinator without filters has its own test)."""
    return read_queryset_specs().map(lambda spec: replace(spec, window=None, combinator=None))


def bare_spec(
    order_by: tuple[str, ...],
    *,
    deferred: Deferred | None = None,
    projection: Projection | None = None,
    annotations: tuple[str, ...] = (),
) -> QuerySetSpec:
    """A spec without filters, excludes, joins or a window (example-based tests of the helpers)."""
    return QuerySetSpec(
        filters=(),
        excludes=(),
        order_by=order_by,
        select_related=(),
        window=None,
        annotations=annotations,
        deferred=deferred,
        projection=projection,
    )


def annotated_spec(annotations: tuple[str, ...], order_by: tuple[str, ...]) -> QuerySetSpec:
    """A spec over all books with only annotations and ordering (example-based tests)."""
    return QuerySetSpec(
        filters=(),
        excludes=(),
        order_by=order_by,
        select_related=(),
        window=None,
        annotations=tuple(sorted(annotations)),
    )


def filtered_spec(
    filters: tuple[tuple[str, Any], ...],
    annotations: tuple[str, ...] = (),
    order_by: tuple[str, ...] = (),
) -> QuerySetSpec:
    """A spec with filters, annotations and ordering only (example-based tests)."""
    return QuerySetSpec(
        filters=filters,
        excludes=(),
        order_by=order_by,
        select_related=(),
        window=None,
        annotations=tuple(sorted(annotations)),
    )


def deferred_spec(
    mode: Literal["only", "defer"],
    fields: tuple[str, ...],
    *,
    select_related: tuple[str, ...] = (),
    annotations: tuple[str, ...] = (),
    order_by: tuple[str, ...] = (),
) -> QuerySetSpec:
    """A spec shaped like the generated ones, with a fixed only()/defer() (example-based tests)."""
    return QuerySetSpec(
        filters=(),
        excludes=(),
        order_by=order_by,
        select_related=select_related,
        window=None,
        annotations=tuple(sorted(annotations)),
        deferred=(mode, fields),
    )


def is_valid_deferral(spec: QuerySetSpec) -> bool:
    """False when the spec defers a relation that select_related traverses (a FieldError).

    A select_related path traverses every relation on the way (`author__profile` traverses
    `author` too). defer() breaks a traversed FK only when it names the FK and none of its fields;
    only() breaks it unless some named field lies under every traversed relation.
    """
    if spec.deferred is None:
        return True
    mode, fields = spec.deferred
    traversed = {
        "__".join(parts[:depth])
        for parts in (path.split("__") for path in spec.select_related)
        for depth in range(1, len(parts) + 1)
    }
    reached = {path for field in fields for path in traversed if field.startswith(f"{path}__")}
    return not ((set(fields) & traversed) - reached) if mode == "defer" else reached == traversed


def expected_error(spec: QuerySetSpec) -> str | None:
    """The error name a differential outcome of `spec` must carry (None: it must succeed)."""
    return None if is_valid_deferral(spec) else error_name(FieldError())


def valid_deferred_specs() -> st.SearchStrategy[QuerySetSpec]:
    """Generated specs that carry an only()/defer() Django accepts."""
    return queryset_specs().filter(
        lambda spec: spec.deferred is not None and is_valid_deferral(spec)
    )


def expected_iterable_class(spec: QuerySetSpec) -> type:
    """The result iterable `build_queryset(spec)` must select (`values()` rows without a projection
    are model instances: ModelIterable is not asked for here, only projections)."""
    return projection_iterable_class((spec.projection or ("values",))[0])


def projection_iterable_class(kind: ProjectionKind) -> type:
    """The result iterable Django selects for a projection kind."""
    return {
        "values": ValuesIterable,
        "values_list": ValuesListIterable,
        "flat": FlatValuesListIterable,
        "named": NamedValuesListIterable,
    }[kind]


def tie_break_is_present(spec: QuerySetSpec) -> bool:
    """A projected `tags__name` is the last ordering key (its rows repeat a book's pk)."""
    fields = spec.projection[1] if spec.projection else ()
    return "tags__name" not in fields or spec.order_by[-1] == "tags__name"


def expected_deferred_loading(spec: QuerySetSpec) -> tuple[frozenset[str], bool]:
    """`query.deferred_loading` a QuerySet built from `spec` must carry: (names, defer flag)."""
    mode, fields = spec.deferred or ("defer", ())
    return frozenset(fields), mode == "defer"


def _shaped_queryset(spec: QuerySetSpec) -> QuerySet[Any]:
    """The QuerySet of `spec` up to the projection (no window, combinator or `none()`)."""
    qs = Book.objects.all()
    for lookup, value in spec.filters:
        qs = qs.filter(**{lookup: value})
    for lookup, value in spec.excludes:
        qs = qs.exclude(**{lookup: value})
    if spec.select_related:
        qs = qs.select_related(*spec.select_related)
    if spec.annotations:
        qs = qs.annotate(**{name: ANNOTATIONS[name]() for name in spec.annotations})
    if spec.deferred:
        mode, fields = spec.deferred
        qs = qs.only(*fields) if mode == "only" else qs.defer(*fields)
    if spec.extra:
        qs = qs.extra(select=_EXTRA_SELECT)
    if spec.distinct:
        qs = qs.distinct()
    qs = qs.order_by(*spec.order_by, "pk")
    return project(qs, spec.projection)


def has_extra_column(qs: Any) -> bool:
    """Whether ``build_queryset`` gave ``qs`` its ``extra()`` column, selected or not (an annotation after 6.1)."""
    columns = {**qs.query.annotations, **vars(qs.query).get("extra", {})}
    return not _EXTRA_SELECT.keys().isdisjoint(columns)


def project(
    qs: QuerySet[Any], projection: Projection | None, expressions: tuple[str, ...] = ()
) -> QuerySet[Any]:
    """`qs` ending in the projection; `expressions` (names from `PROJECTION_EXPRESSIONS`) go to
    values() as keyword arguments and to values_list() as positional ones, after the fields."""
    if projection is None:
        return qs
    kind, fields = projection
    named = {name: PROJECTION_EXPRESSIONS[name]() for name in expressions}
    positional = (*fields, *named.values())
    return {
        "values": lambda: qs.values(*fields, **named),
        "values_list": lambda: qs.values_list(*positional),
        "flat": lambda: qs.values_list(*positional, flat=True),
        "named": lambda: qs.values_list(*positional, named=True),
    }[kind]()


def build_queryset(spec: QuerySetSpec) -> QuerySet[Any]:
    qs = _shaped_queryset(spec)
    if spec.combinator:
        operand = _shaped_queryset(
            replace(spec, filters=(("pk__lte", _COMBINED_PK_LIMIT),), excludes=())
        ).order_by()
        # Django clears the ordering of the combined QuerySet (`_combinator_query`), so the
        # compound statement would only follow `Meta.ordering`; with a multi-valued column such as
        # `tags__name` that leaves ties the server breaks differently on every run. Order the
        # combined QuerySet itself, by the selected terms and the pk.
        qs = getattr(union_part(qs), spec.combinator)(operand).order_by(*spec.order_by, "pk")
    if spec.window:
        qs = qs[spec.window[0] : spec.window[1]]
    if spec.none:
        qs = qs.none()
    return qs


def find_spec_with_combinator(combinator: Combinator) -> QuerySetSpec:
    """A `read_queryset_specs()` example that uses `combinator` (Hypothesis raises `NoSuchExample`
    when the strategy never draws it)."""
    return find(read_queryset_specs(), lambda spec: spec.combinator == combinator)


def find_uncombined_spec_ordered_by_extra() -> QuerySetSpec:
    """A `read_queryset_specs()` example without a combinator that orders by the extra select:
    no selected column is named so, which a combinator spec would have dropped."""
    return find(
        read_queryset_specs(),
        lambda spec: spec.combinator is None and "extra_pages" in spec.order_by,
    )


def combined_spec(spec: QuerySetSpec, combinator: Combinator) -> QuerySetSpec:
    """`spec` combined with a pk range of itself and ordered only by the columns it selects
    (example-based tests of the combinator shape)."""
    return ordered_by_selected_columns(replace(spec, combinator=combinator))


# -- aq(qs).adelete() (#22, ADR-0013) --------------------------------------------------------------
@dataclass(frozen=True)
class DeletionSpec:
    """A delete of the rows of ``root`` (a key of ``tests.support.deletion.live.ROOTS``) selected by
    ``names``."""

    root: str
    names: tuple[str, ...]
    receivers: str = "none"
    """A key of ``tests.support.deletion.live.RECEIVER_CHOICES``: no receivers, receivers for every
    sender, or for one model only."""


@st.composite
def deletion_specs(draw: st.DrawFn) -> DeletionSpec:
    """A root among the on_delete coverage models (PROTECT, RESTRICT, CASCADE, SET_*, DO_NOTHING and
    the DB_* handlers are reached from them), one to three of its rows by name, and the model-signal
    receivers connected while both sides delete."""
    from tests.support.deletion.live import RECEIVER_CHOICES, ROOTS

    root = draw(st.sampled_from(sorted(ROOTS)))
    names = draw(st.lists(st.sampled_from(ROOTS[root][2]), min_size=1, max_size=3, unique=True))
    receivers = draw(st.sampled_from(sorted(RECEIVER_CHOICES)))
    return DeletionSpec(root, tuple(sorted(names)), receivers)

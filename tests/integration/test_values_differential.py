"""`values()` / `values_list()` rows of `aq(qs).alist()` match the sync ORM (issue #13).

Every column type of FieldZoo (and of PgFieldZoo on PostgreSQL), JSON key transforms, expressions
(arithmetic, casts, date truncation, aggregates per group), nullable join paths, re-chained
projections, empty results and the Django 6.1 deprecation of `values_list(flat=True)` without a
field. `test_alist_differential.py` keeps the Book / BookEdition projections of #6; the errors
Django raises while the QuerySet is built are in `test_values_before_io.py`.
"""

from functools import partial

import pytest
from django.db.models import Avg, CharField, Count, F, Max
from django.db.models.functions import Cast, JSONObject, TruncDate, TruncMonth
from hypothesis import given

from harness.catalog.models import Author, Book, BookEdition, FieldZoo
from tests.support.backends import NOT_ON_ORACLE_BEFORE_23, PGCATALOG_ONLY
from tests.support.deprecations import FLAT_WITHOUT_FIELD, differential_allowing_warnings
from tests.support.strategies import (
    ZOO_FIELDS,
    ZOO_KEY_TRANSFORMS,
    ExpressionProjectionSpec,
    ZooProjectionSpec,
    build_expression_projection,
    build_zoo_queryset,
    expression_projection_specs,
    zoo_projection_specs,
)
from tests.support.values_cases import PG_FIELD_ZOO_FIELDS, pg_field_zoo, rows_with_none

ZOO_BUILDS = [
    pytest.param(lambda: FieldZoo.objects.values().order_by("pk"), id="values-all"),
    pytest.param(lambda: FieldZoo.objects.values_list().order_by("pk"), id="values-list-all"),
    pytest.param(
        lambda: FieldZoo.objects.values_list(named=True).order_by("pk"), id="values-list-named-all"
    ),
    pytest.param(
        lambda: FieldZoo.objects.values("json__nested", "json__nested__list__0").order_by("pk"),
        id="values-json-key-transforms",
    ),
    pytest.param(
        lambda: FieldZoo.objects.values_list("json__nested__list__0", flat=True).order_by("pk"),
        id="values-list-flat-json-index",
    ),
    pytest.param(
        lambda: FieldZoo.objects.values_list("char", "json__nested", named=True).order_by("pk"),
        id="values-list-named-json-key",
    ),
]

EXPRESSION_BUILDS = [
    pytest.param(
        lambda: Book.objects.annotate(day=TruncDate("published_at")).values("day").order_by("pk"),
        id="values-trunc-date",
    ),
    pytest.param(
        lambda: Book.objects.values_list(TruncMonth("published_at"), flat=True).order_by("pk"),
        id="values-list-flat-trunc-month",
    ),
    pytest.param(
        lambda: (
            Book.objects.values("author")
            .annotate(avg_price=Avg("price"), n=Count("pk"))
            .order_by("author")
        ),
        id="values-group-by-author-aggregates",
    ),
    pytest.param(
        lambda: Book.objects.values_list(
            F("price") * 2, Cast("pages", output_field=CharField())
        ).order_by("pk"),
        id="values-list-arithmetic-and-cast",
    ),
    pytest.param(
        lambda: Book.objects.values_list(
            F("price") * 2, Cast("pages", output_field=CharField()), named=True
        ).order_by("pk"),
        id="values-list-named-expressions",
    ),
    pytest.param(
        lambda: (
            Book.objects.annotate(n=Count("tags"))
            .values_list("n", "title", named=True)
            .order_by("pk")
        ),
        id="values-list-named-annotation-before-field",
    ),
    pytest.param(
        lambda: Book.objects.annotate(n=Count("tags")).values("n", "title").order_by("pk"),
        id="values-annotation-before-field",
    ),
    pytest.param(
        lambda: Book.objects.values(obj=JSONObject(title="title", pages="pages")).order_by("pk"),
        id="values-json-object-expression",
        marks=NOT_ON_ORACLE_BEFORE_23,
    ),
    pytest.param(
        lambda: Book.objects.values("author").annotate(last=Max("published_at")).order_by("author"),
        id="values-group-by-author-max-datetime",
    ),
]

# Every case meets NULL in some rows (the seed: half the authors have no profile, every ninth no
# publisher, every fifth edition no release date).
NULLABLE_JOIN_BUILDS = [
    pytest.param(
        lambda: Author.objects.values_list("name", "publisher__name").order_by("pk"),
        id="values-list-nullable-foreign-key",
    ),
    pytest.param(
        lambda: Book.objects.values("title", "author__publisher__name").order_by("pk"),
        id="values-nullable-foreign-key-two-levels",
    ),
    pytest.param(
        lambda: Author.objects.values("name", "profile__bio").order_by("pk"),
        id="values-nullable-reverse-one-to-one",
    ),
    pytest.param(
        lambda: Book.objects.values_list("title", "author__profile__website").order_by("pk"),
        id="values-list-nullable-two-level-join",
    ),
    pytest.param(
        lambda: Book.objects.values("pk", "editions__released").order_by("pk", "editions__number"),
        id="values-reverse-foreign-key-nullable-column",
    ),
]

RECHAIN_BUILDS = [
    pytest.param(
        lambda: BookEdition.objects.values_list("book__author__name", flat=True).order_by("pk"),
        id="values-list-flat-composite-pk-join",
    ),
    pytest.param(
        lambda: Book.objects.values_list("title", "title", named=True).order_by("pk"),
        id="values-list-named-same-field-twice",
    ),
    pytest.param(
        lambda: Book.objects.values_list("pk", "id", named=True).order_by("pk"),
        id="values-list-named-pk-and-id",
    ),
    pytest.param(
        lambda: Book.objects.values("title").values_list("pages", flat=True).order_by("pk"),
        id="values-then-values-list-flat",
    ),
    pytest.param(
        lambda: Book.objects.values_list("title", named=True).values("pages").order_by("pk"),
        id="values-list-named-then-values",
    ),
    pytest.param(
        lambda: Book.objects.values("title").values().order_by("pk"), id="values-then-values-all"
    ),
]


@pytest.mark.parametrize("build", ZOO_BUILDS + EXPRESSION_BUILDS + RECHAIN_BUILDS)
async def test_alist_of_projected_rows_matches_sync(differential, build):
    # when
    result = await differential(build)
    # then
    assert result.sync_outcome.error is None
    assert len(result.sync_outcome.rows) > 0
    assert result.async_outcome == result.sync_outcome


@pytest.mark.parametrize("field", [*ZOO_FIELDS, *ZOO_KEY_TRANSFORMS])
async def test_alist_of_a_flat_field_zoo_column_matches_sync(differential, field):
    # given
    spec = ZooProjectionSpec(filters=(), order_by=(), projection=("flat", (field,)))
    # when
    result = await differential(partial(build_zoo_queryset, spec))
    # then
    assert result.sync_outcome.error is None
    assert len(result.sync_outcome.rows) == 4
    assert result.async_outcome == result.sync_outcome


async def test_alist_of_values_list_flat_without_a_field_warns_and_returns_rows_like_sync(
    async_env,
):
    # given: Django 6.1 deprecates the call; each side records its warnings over the build,
    # aq() and the evaluation instead of failing on them (`filterwarnings = error`)
    build = partial(FieldZoo.objects.values_list, flat=True)
    # when
    warned = await differential_allowing_warnings(lambda: build().order_by("pk"))
    # then
    assert warned.sync_warnings == (FLAT_WITHOUT_FIELD,)
    assert warned.async_warnings == warned.sync_warnings
    assert len(warned.result.sync_outcome.rows) == 4
    assert warned.result.async_outcome == warned.result.sync_outcome


@pytest.mark.parametrize("build", NULLABLE_JOIN_BUILDS)
async def test_alist_of_rows_through_a_nullable_join_matches_sync_null_rows_included(
    differential, build
):
    # when
    result = await differential(build)
    # then
    assert result.sync_outcome.error is None
    assert rows_with_none(result.sync_outcome) > 0
    assert result.async_outcome == result.sync_outcome


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(
            lambda: Book.objects.filter(pages__lt=0).values("title").order_by("pk"),
            id="values",
        ),
        pytest.param(
            lambda: Book.objects.filter(pages__lt=0).values_list("title", named=True),
            id="values-list-named",
        ),
        pytest.param(
            lambda: Book.objects.filter(pages__lt=0).values_list("title", flat=True),
            id="values-list-flat",
        ),
    ],
)
async def test_alist_of_a_projection_without_matching_rows_matches_sync(differential, build):
    # when: the filter reaches the database (unlike `.none()` or `pk__in=[]`)
    result = await differential(build)
    # then
    assert result.sync_outcome.error is None
    assert result.sync_outcome.rows == ()
    assert result.async_outcome == result.sync_outcome


@PGCATALOG_ONLY
@pytest.mark.parametrize(
    "build",
    [
        pytest.param(partial(pg_field_zoo, "values"), id="values-all"),
        pytest.param(partial(pg_field_zoo, "values_list"), id="values-list-all"),
        pytest.param(partial(pg_field_zoo, "named"), id="values-list-named-all"),
    ],
)
async def test_alist_of_postgresql_field_zoo_projections_matches_sync(differential, build):
    # when
    result = await differential(build)
    # then
    assert result.sync_outcome.error is None
    assert len(result.sync_outcome.rows) == 4
    assert result.async_outcome == result.sync_outcome


@PGCATALOG_ONLY
@pytest.mark.parametrize("field", PG_FIELD_ZOO_FIELDS)
async def test_alist_of_a_flat_postgresql_field_zoo_column_matches_sync(differential, field):
    # when
    result = await differential(partial(pg_field_zoo, "flat", field))
    # then
    assert result.sync_outcome.error is None
    assert len(result.sync_outcome.rows) == 4
    assert result.async_outcome == result.sync_outcome


@given(spec=zoo_projection_specs())
async def test_alist_of_random_field_zoo_projections_matches_sync(
    differential, spec: ZooProjectionSpec
):
    # given
    build = partial(build_zoo_queryset, spec)
    # when
    result = await differential(build)
    # then
    assert result.sync_outcome.error is None
    assert result.async_outcome == result.sync_outcome


@given(spec=expression_projection_specs())
async def test_alist_of_random_expression_projections_matches_sync(
    differential, spec: ExpressionProjectionSpec
):
    # given
    build = partial(build_expression_projection, spec)
    # when
    result = await differential(build)
    # then
    assert result.sync_outcome.error is None
    assert result.async_outcome == result.sync_outcome

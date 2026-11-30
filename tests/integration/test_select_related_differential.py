"""`select_related` instances of `aq(qs).alist()` match the sync ORM (issue #12).

Snapshots compare every object cached in `_state.fields_cache`, recursively, so "loaded as None"
(a NULL FK, a missing reverse one-to-one) differs from "not loaded". Covers other root models,
reverse one-to-ones, the self-referential `Category.parent` chain, multi-table inheritance
(`Place` -> `Restaurant`), `FilteredRelation` and the combinations with annotate / distinct /
union, the errors of invalid names and the Django 6.1 deprecation of `select_related()` without
arguments. `test_alist_differential.py` keeps the Book select_related cases of #6; the
deprecation as an error while the QuerySet is built is in `test_select_related_before_io.py`.
"""

from functools import partial

import pytest
from django.db.models import Count, FilteredRelation, Q
from hypothesis import given

from harness.catalog.models import (
    Author,
    AuthorProfile,
    Book,
    BookEdition,
    Category,
    Comment,
    Place,
    Restaurant,
)
from harness.seed import N_RESTAURANTS
from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.deprecations import NO_ARGUMENTS, differential_allowing_warnings
from tests.support.select_related_cases import (
    annotation_set_flags,
    aobjects_differential,
    none_depths,
)
from tests.support.strategies import (
    RootedSelectSpec,
    build_rooted_queryset,
    rooted_select_related_specs,
)

pytestmark = XFAIL_UNTIL_ASYNCMY


def _union_with_select_related():
    head = Book.objects.select_related("author").filter(pk__lt=5)
    return head.union(Book.objects.select_related("author").filter(pk__gt=95)).order_by("pk")


RELATION_BUILDS = [
    pytest.param(
        lambda: Book.objects.select_related("author").select_related(None).order_by("pk"),
        id="select-related-none-clears",
    ),
    pytest.param(
        lambda: AuthorProfile.objects.select_related("author__publisher").order_by("pk"),
        id="one-to-one-then-nullable-foreign-key",
    ),
    pytest.param(
        lambda: Author.objects.select_related("profile").order_by("pk"),
        id="reverse-one-to-one",
    ),
    pytest.param(
        lambda: Author.objects.select_related("publisher").order_by("pk"),
        id="nullable-foreign-key",
    ),
    pytest.param(
        lambda: Book.objects.select_related("author__publisher", "author__profile").order_by("pk"),
        id="two-branches",
    ),
    pytest.param(
        lambda: BookEdition.objects.select_related("book__author__publisher").order_by("pk"),
        id="composite-pk-three-levels",
    ),
    pytest.param(
        lambda: Comment.objects.select_related("content_type").order_by("pk"),
        id="content-type",
    ),
    pytest.param(
        lambda: (
            Author.objects.annotate(
                kr_publisher=FilteredRelation("publisher", condition=Q(publisher__country="KR"))
            )
            .select_related("kr_publisher")
            .order_by("pk")
        ),
        id="filtered-relation",
    ),
    pytest.param(
        lambda: Book.objects.select_related("author").annotate(n_tags=Count("tags")).order_by("pk"),
        id="annotate",
    ),
    pytest.param(
        lambda: (
            Book.objects.filter(tags__isnull=False)
            .select_related("author__publisher")
            .distinct()
            .order_by("pk")
        ),
        id="distinct",
    ),
    pytest.param(_union_with_select_related, id="union-of-select-related-operands"),
]

INHERITANCE_BUILDS = [
    pytest.param(
        lambda: Restaurant.objects.defer("name").order_by("pk"),
        id="multi-table-child-deferred-parent-field",
    ),
    pytest.param(
        lambda: (
            Place.objects.select_related("restaurant")
            .only("name", "restaurant__seats")
            .order_by("pk")
        ),
        id="multi-table-child-from-parent-only",
    ),
    pytest.param(lambda: Restaurant.objects.order_by("pk"), id="multi-table-child"),
    pytest.param(
        lambda: Place.objects.select_related("restaurant").order_by("pk"),
        id="multi-table-child-from-parent",
    ),
    pytest.param(
        lambda: Restaurant.objects.select_related("owner").order_by("pk"),
        id="multi-table-child-parent-foreign-key",
    ),
    pytest.param(
        lambda: Restaurant.objects.select_related("place_ptr").order_by("pk"),
        id="multi-table-parent-link",
    ),
    pytest.param(
        lambda: Place.objects.select_related("restaurant", "owner__profile").order_by("pk"),
        id="multi-table-child-and-parent-foreign-key",
    ),
    pytest.param(
        lambda: Category.objects.select_related("parent").order_by("pk"),
        id="self-referential",
    ),
    pytest.param(
        lambda: Category.objects.select_related("parent__parent").order_by("pk"),
        id="self-referential-two-levels",
    ),
]


@pytest.mark.parametrize("build", RELATION_BUILDS + INHERITANCE_BUILDS)
async def test_alist_of_select_related_instances_matches_sync(differential, build):
    # when
    result = await differential(build)
    # then
    assert result.sync_outcome.error is None
    assert len(result.sync_outcome.rows) > 0
    assert result.async_outcome == result.sync_outcome


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: Book.objects.select_related("nope"), id="unknown-name"),
        pytest.param(lambda: Book.objects.select_related("tags"), id="many-to-many"),
        pytest.param(lambda: Author.objects.select_related("books"), id="reverse-foreign-key"),
        pytest.param(lambda: Book.objects.select_related("title"), id="non-relational"),
        pytest.param(lambda: Book.objects.select_related("author__nope"), id="nested-unknown-name"),
    ],
)
async def test_alist_of_an_invalid_select_related_raises_the_sync_field_error(differential, build):
    # when
    result = await differential(build)
    # then
    assert result.sync_outcome.error == "django.core.exceptions.FieldError"
    assert result.async_outcome == result.sync_outcome


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: Book.objects.select_related().order_by("pk"), id="book"),
        pytest.param(lambda: BookEdition.objects.select_related().order_by("pk"), id="edition"),
        pytest.param(lambda: Restaurant.objects.select_related().order_by("pk"), id="restaurant"),
        pytest.param(lambda: Category.objects.select_related().order_by("pk"), id="category"),
    ],
)
async def test_alist_of_select_related_without_arguments_warns_and_returns_instances_like_sync(
    async_env, build
):
    # when: Django 6.1 deprecates the no-argument form (it follows the non-null FKs only); each
    # side records its warnings over the build, aq() and the evaluation instead of failing on them
    warned = await differential_allowing_warnings(build)
    # then
    assert warned.sync_warnings == (NO_ARGUMENTS,)
    assert warned.async_warnings == warned.sync_warnings
    assert len(warned.result.sync_outcome.rows) > 0
    assert warned.result.async_outcome == warned.result.sync_outcome


# A FilteredRelation is not here: Django sets it as a plain attribute (an annotation in the
# snapshot), and only on rows whose relation matched, not in `_state.fields_cache`; it has its
# own test below.
@pytest.mark.parametrize(
    ("build", "path", "depths"),
    [
        pytest.param(
            lambda: Category.objects.select_related("parent__parent").order_by("pk"),
            ("parent", "parent"),
            {1, 2},
            id="self-referential-two-levels",
        ),
        pytest.param(
            lambda: Place.objects.select_related("restaurant").order_by("pk"),
            ("restaurant",),
            {1},
            id="multi-table-child-from-parent",
        ),
        pytest.param(
            lambda: Restaurant.objects.select_related("owner").order_by("pk"),
            ("owner",),
            {1},
            id="multi-table-child-parent-foreign-key",
        ),
        pytest.param(
            lambda: Place.objects.select_related("owner__profile").order_by("pk"),
            ("owner", "profile"),
            {1, 2},
            id="nullable-foreign-key-then-reverse-one-to-one",
        ),
        pytest.param(
            lambda: Author.objects.select_related("profile").order_by("pk"),
            ("profile",),
            {1},
            id="reverse-one-to-one",
        ),
        pytest.param(
            lambda: Author.objects.select_related("publisher").order_by("pk"),
            ("publisher",),
            {1},
            id="nullable-foreign-key",
        ),
        pytest.param(
            lambda: AuthorProfile.objects.select_related("author__publisher").order_by("pk"),
            ("author", "publisher"),
            {2},
            id="one-to-one-then-nullable-foreign-key",
        ),
    ],
)
async def test_alist_of_select_related_loads_none_at_the_sync_depths(
    differential, build, path, depths
):
    # when
    result = await differential(build)
    # then: the seed has a None at these depths, so "loaded as None" is really compared
    assert none_depths(result.sync_outcome, *path) == depths
    assert result.async_outcome == result.sync_outcome


@pytest.mark.parametrize("op", ["get", "first"])
@pytest.mark.parametrize(
    ("build", "path", "depths"),
    [
        pytest.param(
            lambda: Place.objects.select_related("restaurant").filter(name="place-0"),
            ("restaurant",),
            {1},
            id="missing-multi-table-child",
        ),
        pytest.param(
            lambda: Category.objects.select_related("parent__parent").filter(name="child-0-0"),
            ("parent", "parent"),
            {2},
            id="missing-grandparent",
        ),
    ],
)
async def test_a_single_read_of_select_related_loads_none_like_sync(
    differential, build, path, depths, op
):
    # when
    result = await differential(build, op)
    # then
    assert none_depths(result.sync_outcome, *path) == depths
    assert result.async_outcome == result.sync_outcome


async def test_alist_of_a_filtered_relation_leaves_unmatched_rows_without_it_like_sync(
    differential,
):
    # given: over a nullable FK Django joins a FilteredRelation with LEFT OUTER JOIN (over a
    # non-null one it is an INNER JOIN that drops the rows instead)
    build = partial(
        Author.objects.annotate(
            kr_publisher=FilteredRelation("publisher", condition=Q(publisher__country="KR"))
        ).select_related,
        "kr_publisher",
    )
    # when
    result = await differential(build)
    # then: Django sets the attribute only on the authors whose publisher matched
    assert annotation_set_flags(result.sync_outcome, "kr_publisher") == {True, False}
    assert result.async_outcome == result.sync_outcome


async def test_aobjects_of_a_multi_table_child_reads_its_own_rows_like_sync(async_env):
    # when
    result = await aobjects_differential(Restaurant)
    # then
    assert len(result.sync_outcome.rows) == N_RESTAURANTS
    assert result.async_outcome == result.sync_outcome


@given(spec=rooted_select_related_specs())
async def test_alist_of_random_rooted_select_related_matches_sync(
    differential, spec: RootedSelectSpec
):
    # given
    build = partial(build_rooted_queryset, spec)
    # when
    result = await differential(build)
    # then
    assert result.sync_outcome.error is None
    assert result.async_outcome == result.sync_outcome

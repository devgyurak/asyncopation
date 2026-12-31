"""A declared query compared with ``""`` on Oracle, where it is NULL, against ``filter()`` (ADR-0020 Decision 4)."""

import pytest
from django.db.models import BooleanField, Case, Count, F, FilteredRelation, Q, Value, When
from django.db.models.expressions import RawSQL
from django.db.models.functions import Coalesce, Lower, Upper
from django.db.models.lookups import Exact
from hypothesis import given

from asyncopation import Param, declare
from harness.catalog.models import Artist, Author, Book
from tests.support.compile_wrappers import make_wrapper
from tests.support.declared import compiled_with
from tests.support.oracle_rows import (
    ANY_QUERIES,
    PLAIN_QUERIES,
    City,
    Guest,
    Host,
    Hut,
    Post,
    Spot,
    Street,
    Tent,
    Walk,
    has_missing_relations,
    rows_of_filter_and_declared,
    rows_unless_refused,
)
from tests.support.oracle_wrappers import (
    SERVERS,
    filter_and_declared,
    fresh_wrapper,
    on_another_alias,
    without_the_note,
)
from tests.support.wrapper_timezone import BUILDERS

EMPTY, A, B = {"value": ""}, {"value": "a"}, {"value": "b"}
TITLE = Book._meta.get_field("title").get_col("catalog_book")
FLAG = Case(When(~Q(country__size=1), then=Value(1)), default=Value(0))


@pytest.mark.parametrize(
    "values",
    [[EMPTY], [A, EMPTY], [EMPTY, A], [A, EMPTY, B]],
    ids=["first", "last", "before", "between"],
)
@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda v: Book.objects.filter(title=v("value")), id="column"),
        pytest.param(lambda v: Book.objects.filter(author__name=v("value")), id="relation"),
        pytest.param(
            lambda v: Book.objects.filter(Q(author__name=v("value")) | Q(pages=1)), id="or"
        ),
        pytest.param(
            lambda v: City.objects.filter(home=v("value")).select_related("home"), id="key"
        ),
    ],
)
def test_a_declared_query_compares_an_empty_string_as_filter_does_on_oracle(build, values):
    # when: in this order
    expected, found = filter_and_declared(build, *values)
    # then
    assert found == expected
    assert str(found).count("IS NULL") == 1


@pytest.mark.parametrize(
    "values",
    [{"title": "", "name": "a"}, {"title": "a", "name": ""}, {"title": "", "name": ""}],
    ids=["first", "second", "both"],
)
def test_one_of_several_values_is_an_empty_string_on_oracle(values):
    # when
    expected, found = filter_and_declared(
        lambda v: Book.objects.filter(title=v("title"), author__name=v("name"), pages=1),
        {"title": "a", "name": "b"},
        values,
    )
    # then
    assert found == expected


@pytest.mark.parametrize("values", [[EMPTY], [A, EMPTY, B]], ids=["first", "between"])
@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda v: Book.objects.exclude(title=v("value")), id="negated"),
        pytest.param(
            lambda v: Book.objects.exclude(title=v("value"), title__isnull=False),
            id="negated-with-a-condition-like-djangos",
        ),
        pytest.param(
            lambda v: Host.objects.exclude(ip=v("value"), ip__isnull=False),
            id="negated-with-only-a-condition-like-djangos",
        ),
        pytest.param(
            lambda v: Host.objects.exclude(Q(ip=v("value")) | Q(ip__isnull=False)),
            id="negated-or-with-a-condition-like-djangos",
        ),
        pytest.param(
            lambda v: Author.objects.exclude(publisher__name=v("value")).filter(
                publisher__name="x"
            ),
            id="negated-with-an-inner-join",
        ),
        pytest.param(
            lambda v: Book.objects.filter(~(Q(pages=1) & (Q(title=v("value")) | Q(pages=2)))),
            id="nested-negation",
        ),
        pytest.param(lambda v: Book.objects.exclude(~Q(title=v("value"))), id="negated-twice"),
        pytest.param(
            lambda v: Author.objects.filter(publisher__name=v("value")),
            id="relation-that-may-be-missing",
        ),
        pytest.param(
            lambda v: Author.objects.exclude(~Q(publisher__name=v("value"))),
            id="negated-twice-and-a-relation-that-may-be-missing",
        ),
        pytest.param(
            lambda v: City.objects.filter(country=v("value")).exclude(country__name="x"),
            id="before-a-negated-text-of-the-relation",
        ),
        pytest.param(
            lambda v: City.objects.filter(country=v("value")).exclude(home__size=1),
            id="before-a-negated-number-of-another-relation",
        ),
        pytest.param(
            lambda v: City.objects.filter(home__name=v("value")).exclude(home__size=1),
            id="before-a-negated-number-of-a-relation-that-is-there",
        ),
        pytest.param(
            lambda v: City.objects.filter(Q(country=v("value")) | Q(country__size=1)),
            id="or-a-number-of-the-relation",
        ),
        pytest.param(
            lambda v: Book.objects.exclude(Q(title=v("value")) | Q(author__name=v("value"))),
            id="two-in-one-negated-filter",
        ),
        pytest.param(
            lambda v: City.objects.filter(Q(country=v("value")) | Q(country__name__icontains="x")),
            id="with-a-pattern-on-the-relation",
        ),
        pytest.param(
            lambda v: Book.objects.annotate(n=F("pages") + 1).filter(title=v("value"), n=2),
            id="annotation-without-a-negation",
        ),
        pytest.param(
            lambda v: City.objects.filter(country=v("value")).order_by(F("name").desc()),
            id="column-in-the-ordering",
        ),
        pytest.param(
            lambda v: City.objects.filter(country=v("value")).order_by(FLAG, Lower("name")),
            id="expressions-in-the-ordering",
        ),
        pytest.param(
            lambda v: City.objects.filter(country=v("value")).filter(Exact(Upper(F("name")), "A")),
            id="function-of-another-column",
        ),
        pytest.param(
            lambda v: (
                Book.objects.filter(pages=1) & Book.objects.exclude(title=v("value"), pages=2)
            ),
            id="negated-in-another-queryset",
        ),
        pytest.param(
            lambda v: City.objects.filter(name="a") & City.objects.filter(country=v("value")),
            id="missing-relation-in-another-queryset",
        ),
        pytest.param(lambda v: Author.objects.filter(books__title=v("value")), id="reverse"),
        pytest.param(
            lambda v: Artist.objects.filter(songs__album__title=v("value")),
            id="behind-a-relation-that-may-be-missing",
        ),
        pytest.param(
            lambda v: City.objects.filter(country=v("value")).select_related("country"),
            id="key-of-a-relation-that-may-be-missing",
        ),
        pytest.param(
            lambda v: City.objects.filter(country__pk=v("value")).order_by("country__name"),
            id="key-and-ordering",
        ),
        pytest.param(lambda v: City.objects.filter(country=v("value")), id="key-alone"),
        pytest.param(
            lambda v: Post.objects.exclude(zone=v("value")).select_related("zone__country"),
            id="negated-key-that-is-a-key-again-and-never-null",
        ),
        pytest.param(
            lambda v: Post.objects.filter(zone__country=v("value")).select_related("zone__country"),
            id="key-that-is-a-key-again-and-never-null",
        ),
        pytest.param(
            lambda v: Post.objects.filter(zone__country__name=v("value")).exclude(zone="a"),
            id="before-a-negated-key-that-is-never-null",
        ),
        pytest.param(
            lambda v: Host.objects.filter(parent__ip=v("value")), id="column-that-is-never-null"
        ),
        pytest.param(
            lambda v: Walk.objects.filter(street__city__home__name=v("value")),
            id="behind-a-missing-relation-that-is-there",
        ),
        pytest.param(
            lambda v: Spot.objects.filter(zone__country=v("value")).select_related("zone__country"),
            id="key-that-is-a-key-again",
        ),
        pytest.param(
            lambda v: Book.objects.filter(Q(title=v("value")) ^ Q(author__name="x")), id="xor"
        ),
        pytest.param(
            lambda v: Book.objects.filter(Q(author__name=v("value")) ^ Q(title="x")),
            id="xor-with-a-relation-that-is-there",
        ),
    ],
)
def test_the_conditions_and_joins_follow_an_empty_string_on_oracle(build, values):
    # when
    expected, found = filter_and_declared(build, *values)
    # then
    assert found == expected


@pytest.mark.parametrize(
    "condition",
    [
        ("exact", "a"),
        ("iexact", "a"),
        ("gt", "a"),
        ("gte", "a"),
        ("lt", "a"),
        ("lte", "a"),
        ("in", ["a", "b"]),
        ("contains", "a"),
        ("icontains", "a"),
        ("startswith", "a"),
        ("istartswith", "a"),
        ("endswith", "a"),
        ("iendswith", "a"),
        ("isnull", False),
        ("range", ("a", "b")),
        ("regex", "a"),
        ("iregex", "a"),
    ],
    ids=lambda condition: condition[0],
)
def test_every_plain_condition_on_the_relation_is_taken_on_oracle(condition):
    # given
    lookup, value = condition
    # when
    expected, found = filter_and_declared(
        lambda v: City.objects.filter(
            Q(country=v("value")) | Q((f"country__name__{lookup}", value))
        ),
        EMPTY,
    )
    # then
    assert found == expected


@pytest.mark.parametrize("backend", ["oracle", "postgresql", "mysql"])
@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda v: Book.objects.filter(Exact(TITLE, v("value"))), id="alone"),
        pytest.param(
            lambda v: Book.objects.filter(Exact(TITLE, v("value")), pages=1), id="with-another"
        ),
        pytest.param(lambda v: Book.objects.exclude(Exact(TITLE, v("value"))), id="negated"),
        pytest.param(
            lambda v: Book.objects.exclude(Exact(TITLE, v("value")), title__isnull=False),
            id="negated-with-a-condition-like-djangos",
        ),
    ],
)
def test_a_comparison_built_by_hand_stays_what_filter_makes_of_it(build, backend):
    # given: Django does not make IS NULL of an expression
    wrapper = BUILDERS[backend]("default")
    # when
    expected, found = filter_and_declared(build, A, EMPTY, B, wrapper=wrapper)
    # then
    assert found == expected


NEGATED_TWICE = (
    "AND",
    True,
    ("AND", True, ("country__size", 1), ("home__size", 1)),
    ("home__size", 1),
)


@pytest.mark.parametrize(
    ("kind", "condition"),
    [
        pytest.param("filter", ("country__size__isnull", True), id="isnull"),
        pytest.param("exclude", ("country__size__isnull", True), id="negated-isnull"),
        pytest.param("filter", ("country__size", 1), id="number"),
        pytest.param("filter", ("country__name", "a"), id="text"),
        pytest.param("exclude", ("country__name", "a"), id="negated-text"),
        pytest.param("filter", ("country__name__in", ["a"]), id="in"),
        pytest.param("exclude", ("country__name__in", ["a"]), id="negated-in"),
        pytest.param("filter", ("country__name__lt", "b"), id="text-by-size"),
        pytest.param("exclude", ("country", "a"), id="negated-key"),
        pytest.param("filter", NEGATED_TWICE, id="number-negated-twice"),
        pytest.param("filter", ("country__size__range", (0, 2)), id="number-in-a-range"),
        pytest.param("filter", ("country__size__in", [1, 2]), id="number-in-a-list"),
        pytest.param("filter", ("country__rich", True), id="boolean"),
        pytest.param("filter", ("country__area__gt", 1.0), id="float-by-size"),
        pytest.param("exclude", ("country__area", 1.0), id="negated-number-that-may-be-null"),
        pytest.param("exclude", ("country__area__lt", 2.0), id="negated-float-by-size"),
    ],
)
def test_a_condition_on_the_missing_relation_finds_the_rows_of_filter_on_oracle(kind, condition):
    # when: the SQL may have an outer join where filter() has an inner one
    spec = (City, (("filter", ("country", ["empty"])), (kind, condition)), "", "country")
    expected, found = rows_of_filter_and_declared(spec, range(8))
    # then
    assert found == expected


@given(spec=PLAIN_QUERIES)
def test_a_plain_declared_query_finds_the_rows_of_filter_for_an_empty_string(spec):
    # when: one that is refused fails here
    expected, found = rows_of_filter_and_declared(spec, range(8))
    # then
    assert found == expected


@given(spec=ANY_QUERIES)
def test_a_declared_query_never_finds_other_rows_than_filter_for_an_empty_string(spec):
    # when
    expected, found = rows_unless_refused(spec, range(4))
    # then
    assert found == expected


@pytest.mark.parametrize("model", [City, Street, Walk, Host, Spot])
def test_the_rows_of_the_random_queries_have_the_relation_and_miss_it(model):
    # when
    found = has_missing_relations(model, range(4))
    # then
    assert found


NO_ANNOTATIONS = "annotate"
TITLED = Book.objects.alias(t=F("title"))
NO_CONSTRAINT = "not a foreign key with a constraint"
NEVER_NULL = "a column that is never NULL"
NOT_PLAIN = "an XOR, an expression, or a condition"


@pytest.mark.parametrize("values", [[EMPTY], [A, EMPTY]], ids=["first", "after-another"])
@pytest.mark.parametrize(
    ("reason", "build"),
    [
        pytest.param(
            NO_ANNOTATIONS,
            lambda v: City.objects.alias(n=F("name")).exclude(Q(n=v("value")) & Q(home__size=1)),
            id="negated-alias-of-a-column",
        ),
        pytest.param(
            NO_ANNOTATIONS,
            lambda v: City.objects.alias(n=F("name")).exclude(n=v("value")),
            id="negated-alias-alone",
        ),
        pytest.param(
            NO_ANNOTATIONS,
            lambda v: Book.objects.all() & TITLED.exclude(t=v("value")),
            id="negated-alias-of-another-queryset",
        ),
        pytest.param(
            NO_ANNOTATIONS,
            lambda v: Book.objects.filter(pk=3) | TITLED.exclude(Q(t=v("value")), Q(pages=1)),
            id="negated-alias-of-another-queryset-with-a-condition",
        ),
        pytest.param(
            NO_ANNOTATIONS,
            lambda v: Book.objects.all() & TITLED.exclude(Q(t=v("value")), Q(title__isnull=False)),
            id="negated-alias-of-another-queryset-with-a-condition-like-djangos",
        ),
        pytest.param(
            NO_ANNOTATIONS,
            lambda v: (
                City.objects.all() & City.objects.alias(n=F("country__name")).filter(n=v("value"))
            ),
            id="missing-relation-by-an-alias-of-another-queryset",
        ),
        pytest.param(
            NO_ANNOTATIONS,
            lambda v: City.objects.filter(country=v("value")).annotate(flag=FLAG),
            id="condition-in-an-annotation",
        ),
        pytest.param(
            NO_ANNOTATIONS,
            lambda v: (
                City.objects.filter(country__name=v("value"))
                .values("home")
                .annotate(n=Count("pk", filter=~Q(country__size=1)))
            ),
            id="condition-in-an-aggregate",
        ),
        pytest.param(
            NO_ANNOTATIONS,
            lambda v: City.objects.annotate(r=FilteredRelation("country")).filter(
                r__name=v("value")
            ),
            id="filtered-relation",
        ),
        pytest.param(
            NO_ANNOTATIONS,
            lambda v: City.objects.filter(country=v("value")).annotate(
                r=FilteredRelation("country")
            ),
            id="filtered-relation-after-the-filter",
        ),
        pytest.param(
            NO_ANNOTATIONS,
            lambda v: (
                City.objects.all()
                & City.objects.annotate(r=FilteredRelation("country")).filter(r__name=v("value"))
            ),
            id="filtered-relation-of-another-queryset",
        ),
        pytest.param(
            NO_CONSTRAINT,
            lambda v: Hut.objects.exclude(country=v("value")).order_by("country__name"),
            id="relation-over-another-column",
        ),
        pytest.param(
            NO_CONSTRAINT,
            lambda v: Tent.objects.filter(country=v("value")),
            id="key-without-a-constraint",
        ),
        pytest.param(
            NO_CONSTRAINT,
            lambda v: Guest.objects.exclude(camp__name=v("value")).select_related("camp__country"),
            id="selected-without-a-constraint",
        ),
        pytest.param(
            NO_CONSTRAINT,
            lambda v: Guest.objects.filter(camp__name=v("value"), camp=1).order_by(
                "camp__country__name"
            ),
            id="ordered-without-a-constraint",
        ),
        pytest.param(
            NEVER_NULL,
            lambda v: Host.objects.exclude(parent__ip=v("value")),
            id="negated-column-that-is-never-null",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: City.objects.filter(~(Q(country__name=v("value")) ^ Q(name="a"))),
            id="negated-xor",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: City.objects.exclude(Q(name="x") ^ Q(country__name="y")).filter(
                country=v("value")
            ),
            id="beside-an-xor",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: City.objects.filter(country=v("value")).exclude(country__size=1),
            id="negated-number",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: City.objects.filter(country=v("value")).exclude(country__size__range=(0, 2)),
            id="negated-number-in-a-range",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: City.objects.filter(country=v("value")).exclude(country__rich=True),
            id="negated-boolean",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: Walk.objects.filter(street__city__name=v("value")).exclude(
                street__city__home__size=1
            ),
            id="negated-number-behind-the-relation",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: City.objects.filter(country=v("value"), country__size__lt=10**12),
            id="number-by-size",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: City.objects.filter(country=v("value"), country__size__gt=-(10**12)),
            id="number-by-size-greater",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: City.objects.filter(country=v("value")).filter(name=F("country__name")),
            id="column-of-the-relation-as-value",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: Host.objects.filter(parent__name=v("value")).filter(parent__lt=10**12),
            id="key-by-size",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: City.objects.filter(country=v("value")).filter(
                name=Coalesce(F("country__name"), Value("a"))
            ),
            id="expression-of-the-relation-as-value",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: City.objects.filter(country=v("value")).filter(
                Exact(Upper(F("country__name")), "A")
            ),
            id="function-of-the-relation",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: City.objects.filter(country=v("value")).filter(country__name=F("name")),
            id="column-as-value",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: City.objects.filter(country=v("value")).filter(
                name__in=["a", Coalesce(F("country__name"), Value("a"))]
            ),
            id="expression-in-a-list",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: City.objects.filter(country=v("value")).filter(
                Case(When(~Q(country__size=1), then=Value(True)), default=Value(False))
            ),
            id="expression-as-filter",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: City.objects.filter(country=v("value")).filter(
                RawSQL("1 = 1", (), BooleanField())
            ),
            id="raw-sql",
        ),
        pytest.param(
            NOT_PLAIN,
            lambda v: City.objects.filter(country=v("value")).filter(country__name__in=["a", None]),
            id="none-in-a-list",
        ),
    ],
)
def test_an_empty_string_is_refused_on_oracle_where_the_query_is_not_a_plain_one(
    build, reason, values
):
    # when / then: also when the SQL is there already
    with pytest.raises(
        ValueError, match=f"value is an empty string, which is NULL on Oracle.*{reason}"
    ):
        filter_and_declared(build, *values)


def test_an_empty_string_is_refused_on_oracle_for_a_query_of_an_earlier_version():
    # given
    query = declare(without_the_note(Book.objects.exclude(title=Param("value"))))
    # when / then
    with pytest.raises(ValueError, match=NO_ANNOTATIONS):
        compiled_with(fresh_wrapper(SERVERS["23.26"]), query, EMPTY)


@pytest.mark.filterwarnings("ignore:extra")  # deprecated in Django 6.2
def test_an_empty_string_is_refused_on_oracle_beside_extra():
    # when / then
    with pytest.raises(ValueError, match=NOT_PLAIN):
        filter_and_declared(
            lambda v: City.objects.filter(country=v("value")).extra(where=["1 = 1"]), EMPTY
        )


def test_an_empty_string_is_refused_on_oracle_where_an_outer_join_would_be_locked():
    # when / then
    with pytest.raises(ValueError, match="with select_for_update"):
        filter_and_declared(
            lambda v: City.objects.select_for_update().filter(country=v("value")),
            EMPTY,
            autocommit=False,
        )


def test_a_lock_follows_an_empty_string_on_oracle_where_no_relation_may_be_missing():
    # when
    expected, found = filter_and_declared(
        lambda v: City.objects.select_for_update().exclude(name=v("value")), EMPTY, autocommit=False
    )
    # then
    assert found == expected


def test_the_default_alias_decides_whether_an_empty_string_is_null(alias):
    # given: as in Django
    oracle, postgresql = SERVERS["23.26"], make_wrapper("default")
    # when
    on_oracle = on_another_alias(postgresql, fresh_wrapper(oracle, alias), "")
    on_postgresql = on_another_alias(fresh_wrapper(oracle), make_wrapper(alias), "")
    # then
    assert on_oracle[1] == on_oracle[0]
    assert on_postgresql[1] == on_postgresql[0]
    assert ("IS NULL" in str(on_oracle), "IS NULL" in str(on_postgresql)) == (False, True)


def test_a_declared_query_takes_an_empty_string_elsewhere():
    # given
    query = declare(Author.objects.filter(name=Param("name")))
    # when
    first, second = compiled_with(make_wrapper("default"), query, {"name": "a"}, {"name": ""})
    # then: with the SQL that is there
    assert second.params == ("",)
    assert second.compiler is first.compiler


def test_a_declared_query_takes_every_other_value_on_oracle():
    # given
    query = declare(Book.objects.filter(title=Param("title"), pages__gt=Param("pages")))
    # when
    first, second = compiled_with(
        fresh_wrapper(SERVERS["23.26"]),
        query,
        {"title": "a", "pages": 0},
        {"title": " ", "pages": 1},
    )
    # then
    assert (first.params, second.params) == ((0, "a"), (1, " "))
    assert second.compiler is first.compiler

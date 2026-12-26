"""The compile-only Oracle wrapper: Django's SQL without a connection, for the server it is told about (ADR-0024)."""

import pytest
from django.db.models import F, Q
from hypothesis import given

from asyncopation import Param, declare
from asyncopation.compile.oracle import wrapper_for
from asyncopation.compile.wrapper import CompileOnlyConnectionError
from harness.catalog.models import Artist, Author, Book
from tests.support.compile_wrappers import make_wrapper, pg_info
from tests.support.declared import compiled_with
from tests.support.driver_imports import imported_driver_modules
from tests.support.oracle_rows import QUERIES, City, Host, Hut, Spot, rows_of_filter_and_declared
from tests.support.oracle_wrappers import (
    COMPILED,
    ORACLE_SETTINGS,
    REFUSED,
    SERVERS,
    compile_pair,
    compiled_text,
    filter_and_declared,
    fresh_wrapper,
    info_with,
    on_another_alias,
    registered,
)
from tests.support.wrapper_timezone import wrappers_across

SERVER = pytest.mark.parametrize("server", list(SERVERS))


@SERVER
@pytest.mark.parametrize("name", COMPILED)
def test_the_sql_is_the_one_of_djangos_own_wrapper(name, server):
    # when
    theirs, ours = compile_pair(name, server)
    # then
    assert ours == theirs
    assert ours[0] == "sql"


@SERVER
@pytest.mark.parametrize("name", list(REFUSED))
def test_what_oracle_does_not_have_is_refused_as_django_does(name, server):
    # when
    theirs, ours = compile_pair(name, server)
    # then
    assert ours == theirs == ("raises", "NotSupportedError", REFUSED[name])


@SERVER
def test_an_insert_that_returns_the_key_binds_a_variable_as_django_does(server):
    # when
    theirs, ours = compile_pair("binary_insert", server, returning=True)
    # then
    assert ours == theirs
    assert "RETURNING" in str(ours)
    assert "BoundVar" in str(ours)


@pytest.mark.parametrize(
    ("server", "operator"), [("19", "LIKE TRANSLATE("), ("19-likec", "LIKEC %s")]
)
def test_a_pattern_uses_the_operator_the_server_accepts(server, operator):
    # when
    sql = compiled_text("title_contains_literal_with_wildcards", server)
    # then
    assert operator in sql


def test_a_long_list_of_keys_is_split():
    # when
    short, long = compiled_text("1000-keys", "23.26"), compiled_text("1001-keys", "23.26")
    # then
    assert (short.count(" IN ("), long.count(" IN (")) == (1, 2)


@pytest.mark.parametrize("method", ["connect", "cursor", "ensure_connection", "create_cursor"])
def test_the_wrapper_cannot_connect(method):
    # given
    wrapper = fresh_wrapper(SERVERS["23.26"])
    # when / then
    with pytest.raises(CompileOnlyConnectionError):
        getattr(wrapper, method)()


def test_an_alias_has_one_wrapper(alias):
    # when
    first, second = registered(alias), registered(alias)
    # then
    assert first is second


@pytest.mark.parametrize(
    "change",
    [{"server": "19"}, {"NAME": "other"}, {"OPTIONS": {"threaded": True}}],
    ids=["server", "name", "options"],
)
def test_a_change_makes_a_new_wrapper(alias, change):
    # given
    first = registered(alias)
    # when
    second = registered(alias, **change)
    # then
    assert second is not first


def test_another_like_operator_makes_a_new_wrapper(alias):
    # given
    first = registered(alias, "19")
    # when
    second = wrapper_for(alias, dict(ORACLE_SETTINGS), info_with("19", uses_likec=True))
    # then
    assert first.operators["contains"] != second.operators["contains"]


def test_other_time_zone_settings_make_a_new_wrapper(alias):
    # when
    before, during, after = wrappers_across("oracle", alias, USE_TZ=False, TIME_ZONE="Asia/Seoul")
    # then
    assert during is not before
    assert after is not during


def test_the_wrapper_keeps_a_copy_of_the_settings(alias):
    # given
    settings = dict(ORACLE_SETTINGS)
    first = wrapper_for(alias, settings, SERVERS["19"])
    # when
    settings["NAME"] = "mutated"
    second = wrapper_for(alias, settings, SERVERS["19"])
    # then
    assert (first.settings_dict["NAME"], second.settings_dict["NAME"]) == ("x", "mutated")


def test_the_facts_of_another_server_are_refused(alias):
    # when / then
    with pytest.raises(TypeError, match="expected OracleServerInfo, got PostgreSQLServerInfo"):
        wrapper_for(alias, dict(ORACLE_SETTINGS), pg_info())  # ty: ignore[invalid-argument-type]


def test_the_facts_are_injected_once():
    # given
    wrapper = fresh_wrapper(SERVERS["19"])
    # when / then
    with pytest.raises(RuntimeError, match="once per wrapper"):
        wrapper.apply_server_info(SERVERS["21"])


def test_the_compile_layer_does_not_load_the_driver_by_itself():
    # when
    loaded = imported_driver_modules("asyncopation.compile")
    # then
    assert loaded == "[]"


EMPTY, A, B = {"value": ""}, {"value": "a"}, {"value": "b"}


@pytest.mark.parametrize("values", [[EMPTY], [A, EMPTY], [EMPTY, A], [A, EMPTY, B]])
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


@pytest.mark.parametrize("values", [[A, B], [EMPTY], [A, EMPTY, B]])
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
        pytest.param(lambda v: Book.objects.filter(~~Q(title=v("value"))), id="negated-twice"),
        pytest.param(
            lambda v: Author.objects.filter(publisher__name=v("value")),
            id="relation-that-may-be-missing",
        ),
        pytest.param(
            lambda v: Author.objects.filter(~~Q(publisher__name=v("value"))),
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
            lambda v: Hut.objects.filter(country=v("value")).select_related("country"),
            id="relation-over-another-column",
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
    "condition", [("country__size__isnull", True), ("country__name", "a")], ids=["isnull", "text"]
)
def test_an_outer_join_in_place_of_an_inner_one_finds_the_same_rows_on_oracle(condition):
    # given: filter() has an inner join for the second filter
    spec = (City, (False, ("country", ["empty"])), [(True, condition)], "", "country")
    # when
    expected, found = rows_of_filter_and_declared(spec, range(8))
    # then
    assert found == expected


@given(spec=QUERIES)
def test_a_declared_query_finds_the_rows_of_filter_for_an_empty_string(spec):
    # when: the SQL may have an outer join where filter() has an inner one
    expected, found = rows_of_filter_and_declared(spec, range(8))
    # then
    assert found == expected


@pytest.mark.parametrize("values", [[EMPTY], [A, EMPTY]])
@pytest.mark.parametrize(
    "build",
    [
        pytest.param(
            lambda v: Author.objects.filter(Q(publisher__name=v("value")) ^ Q(name="x")), id="xor"
        ),
        pytest.param(
            lambda v: City.objects.exclude(Q(name="x") ^ Q(country__name="y")).filter(
                country=v("value")
            ),
            id="beside-a-negated-xor",
        ),
        pytest.param(
            lambda v: City.objects.filter(country=v("value")).exclude(country__size=1),
            id="negated-number-of-the-relation",
        ),
        pytest.param(
            lambda v: City.objects.exclude(
                (Q(name="x") | Q(country=v("value"))) & Q(country__size=1)
            ),
            id="negated-together-with-a-number-of-the-relation",
        ),
        pytest.param(
            lambda v: City.objects.filter(country__name=v("value")).filter(
                Q(name="x") | ~Q(country__size__gt=F("country__size") + 1)
            ),
            id="negated-expression-in-an-or",
        ),
        pytest.param(
            lambda v: Host.objects.filter(parent__name=v("value")).exclude(parent__parent__size=1),
            id="negated-number-behind-the-relation",
        ),
        pytest.param(
            lambda v: Host.objects.exclude(parent__ip=v("value")), id="column-that-is-never-null"
        ),
    ],
)
def test_an_empty_string_is_refused_on_oracle_where_the_conditions_depend_on_the_join(
    build, values
):
    # when / then: also when the SQL is there already
    with pytest.raises(ValueError, match="value is an empty string, which is NULL on Oracle"):
        filter_and_declared(build, *values)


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

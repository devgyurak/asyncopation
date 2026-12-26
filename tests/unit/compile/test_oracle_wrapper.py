"""The compile-only Oracle wrapper: Django's SQL without a connection, for the server it is told about (ADR-0024)."""

import pytest
from django.db.models import Q

from asyncopation import Param, declare
from asyncopation.compile.oracle import wrapper_for
from asyncopation.compile.wrapper import CompileOnlyConnectionError
from harness.catalog.models import Author, Book
from tests.support.compile_wrappers import make_wrapper, pg_info
from tests.support.declared import compiled_with
from tests.support.driver_imports import imported_driver_modules
from tests.support.oracle_wrappers import (
    CASES,
    ORACLE_SETTINGS,
    SERVERS,
    compile_pair,
    compiled_text,
    filter_and_declared,
    fresh_wrapper,
    info_with,
    registered,
)

SERVER = pytest.mark.parametrize("server", list(SERVERS))


@SERVER
@pytest.mark.parametrize("name", list(CASES))
def test_the_sql_is_the_one_of_djangos_own_wrapper(name, server):
    # when
    theirs, ours = compile_pair(name, server)
    # then
    assert ours == theirs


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


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda v: Book.objects.filter(title=v("value")), id="column"),
        pytest.param(lambda v: Book.objects.filter(author__name=v("value")), id="relation"),
        pytest.param(
            lambda v: Book.objects.filter(Q(author__name=v("value")) | Q(pages=1)), id="or"
        ),
    ],
)
def test_a_declared_query_compares_an_empty_string_as_filter_does_on_oracle(build):
    # when
    expected, found = filter_and_declared(build, "")
    # then
    assert found == expected
    assert "IS NULL" in str(found)


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda: Book.objects.exclude(title=Param("value")), id="negated"),
        pytest.param(
            lambda: Author.objects.filter(publisher__name=Param("value")),
            id="relation-that-may-be-missing",
        ),
        pytest.param(
            lambda: Author.objects.filter(books__title=Param("value")), id="reverse-relation"
        ),
    ],
)
@pytest.mark.parametrize("values", [[{"value": ""}], [{"value": "a"}, {"value": ""}]])
def test_an_empty_string_that_makes_another_query_on_oracle_is_refused(build, values):
    # given: also when the SQL is there already
    query = declare(build())
    # when / then
    with pytest.raises(ValueError, match="value is NULL"):
        compiled_with(fresh_wrapper(SERVERS["23.26"]), query, *values)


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

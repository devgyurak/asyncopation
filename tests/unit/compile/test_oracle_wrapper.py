"""The compile-only Oracle wrapper: Django's SQL without a connection, for the server it is told about (ADR-0024)."""

import pytest

from asyncopation.compile.oracle import wrapper_for
from asyncopation.compile.wrapper import CompileOnlyConnectionError
from tests.support.compile_wrappers import pg_info
from tests.support.driver_imports import imported_driver_modules
from tests.support.oracle_wrappers import (
    COMPILED,
    ORACLE_SETTINGS,
    REFUSED,
    SERVERS,
    compile_pair,
    compiled_text,
    fresh_wrapper,
    info_with,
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

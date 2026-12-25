"""`aprime_content_types` over a recording driver: statements, cache keys, errors (ADR-0012)."""

import pytest

from tests.support.content_types import (
    Gadget,
    GadgetProxy,
    planned_keys,
    prime,
    prime_all_over_a_cached_row,
    prime_in_pin,
    prime_interrupted,
    prime_routed,
    statement_params,
    statement_sql,
)


async def test_priming_uncached_models_runs_one_statement(compile_env):
    # when
    primed = await prime(compile_env, "author", "book", rows=("author", "book"))
    # then
    assert len(primed.statements) == 1
    assert statement_params(primed) == {"catalog", "author", "book"}


async def test_priming_caches_the_natural_key_and_the_id_of_every_row(compile_env):
    # when
    primed = await prime(compile_env, "author", "book", rows=("author", "book"))
    # then
    assert primed.cached == {"default": {("catalog", "author"), 7, ("catalog", "book"), 8}}


async def test_priming_models_that_are_all_cached_runs_no_statement(compile_env):
    # when
    primed = await prime(compile_env, "author", "book", precached=("author", "book"))
    # then
    assert (primed.statements, primed.error) == ([], "none")


async def test_priming_asks_only_for_the_models_not_cached_yet(compile_env):
    # when
    primed = await prime(compile_env, "author", "book", rows=("book",), precached=("author",))
    # then
    assert statement_params(primed) == {"catalog", "book"}


@pytest.mark.parametrize("models", [("author",), ()], ids=["named-model", "every-model"])
async def test_a_row_cached_under_another_alias_is_primed_on_the_asked_alias(compile_env, models):
    # when: `author` is cached under "default" only and the prime asks for "other"
    primed = await prime(
        compile_env,
        *models,
        rows=("author",),
        precached=("author",),
        precached_on="default",
        using="other",
    )
    # then: each alias has its own entries
    assert len(primed.statements) == 1
    assert primed.cached["other"] == {("catalog", "author"), 7}


async def test_priming_without_models_selects_the_whole_table_in_one_statement(compile_env):
    # when
    primed = await prime(compile_env, rows=("author", "book", "comment"))
    # then
    assert len(primed.statements) == 1
    assert "WHERE" not in statement_sql(primed)


async def test_priming_without_models_caches_every_row_returned(compile_env):
    # when
    primed = await prime(compile_env, rows=("author", "book", "comment"))
    # then
    assert primed.cached == {
        "default": {("catalog", "author"), 7, ("catalog", "book"), 8, ("catalog", "comment"), 9}
    }


async def test_priming_without_models_keeps_the_objects_already_cached(compile_env):
    # when
    kept, added = await prime_all_over_a_cached_row(compile_env)
    # then: as Django's own lookups, a cached object is never replaced
    assert (kept, added) == (True, True)


async def test_priming_models_of_two_apps_asks_for_both_in_one_statement(compile_env):
    # when
    primed = await prime(compile_env, "author", "gadget", rows=("author", "gadget"))
    # then
    assert statement_params(primed) == {"catalog", "author", "content_types_unit", "gadget"}
    assert " OR " in statement_sql(primed)


@pytest.mark.parametrize(
    ("for_concrete_models", "row", "key"),
    [
        pytest.param(True, "gadget", ("content_types_unit", "gadget"), id="concrete"),
        pytest.param(False, "gadgetproxy", ("content_types_unit", "gadgetproxy"), id="proxy"),
    ],
)
async def test_priming_a_proxy_keys_it_as_get_for_models_does(
    compile_env, for_concrete_models, row, key
):
    # when
    primed = await prime(
        compile_env, "gadgetproxy", rows=(row,), for_concrete_models=for_concrete_models
    )
    # then
    assert statement_params(primed) == set(key)
    assert key in primed.cached["default"]


async def test_priming_inside_a_pin_runs_on_the_pinned_connection(compile_env):
    # when
    statements, borrows = await prime_in_pin(compile_env)
    # then: a borrowed executor would have taken a second connection
    assert (statements, borrows) == (1, 1)


async def test_priming_with_using_none_fills_the_alias_the_router_picks(compile_env):
    # when
    routed = await prime_routed(compile_env, "other")
    # then: one routing decision, for ContentType
    assert routed.router_reads == ["contenttypes.ContentType"]
    assert routed.cached_aliases == {"other"}


@pytest.mark.parametrize(
    ("how", "outcome"),
    [("error", "OperationalError"), ("cancel", "CancelledError")],
    ids=["driver-error", "cancelled"],
)
async def test_an_interrupted_prime_leaves_the_cache_unchanged(compile_env, how, outcome):
    # when
    result = await prime_interrupted(compile_env, how)
    # then
    assert result == (outcome, {"default": {("catalog", "book"), 8}})


async def test_priming_without_models_does_not_report_a_missing_row(compile_env):
    # when
    primed = await prime(compile_env, rows=("author",))
    # then
    assert primed.error == "none"


async def test_priming_a_model_without_a_row_raises_does_not_exist_naming_it(compile_env):
    # when
    primed = await prime(compile_env, "author", "book", rows=("author",))
    # then
    assert primed.error.startswith("ContentType.DoesNotExist: No ContentType row on 'default'")
    assert "catalog.book;" in primed.error


async def test_priming_a_model_without_a_row_still_caches_the_rows_found(compile_env):
    # when
    primed = await prime(compile_env, "author", "book", rows=("author",))
    # then
    assert primed.cached == {"default": {("catalog", "author"), 7}}


async def test_priming_an_instance_keys_like_its_model(compile_env):
    # when
    primed = await prime(compile_env, "author", rows=("author",), instance=True)
    # then
    assert primed.cached == {"default": {("catalog", "author"), 7}}


async def test_priming_another_alias_fills_that_alias_only(compile_env):
    # when
    primed = await prime(compile_env, "author", rows=("author",), using="other")
    # then
    assert primed.cached == {"other": {("catalog", "author"), 7}}
    assert compile_env.default.statements == []


async def test_priming_an_unconfigured_alias_raises_connection_does_not_exist(compile_env):
    # when
    primed = await prime(compile_env, "author", using="nope")
    # then: as Django's own lookup and `aq()` raise
    assert primed.error.startswith("ConnectionDoesNotExist: ")
    assert compile_env.default.statements == []


@pytest.mark.parametrize(
    ("for_concrete_models", "expected"),
    [
        pytest.param(True, {("content_types_unit", "gadget")}, id="concrete"),
        pytest.param(False, {("content_types_unit", "gadgetproxy")}, id="proxy"),
    ],
)
def test_a_proxy_is_keyed_as_django_keys_it(for_concrete_models, expected):
    # when
    keys = planned_keys(GadgetProxy, for_concrete_models)
    # then
    assert keys == expected


def test_a_concrete_model_keys_the_same_for_both_settings():
    # when
    keys = (planned_keys(Gadget, True), planned_keys(Gadget, False))
    # then
    assert keys == ({("content_types_unit", "gadget")}, {("content_types_unit", "gadget")})


def test_the_package_attribute_is_the_helper():
    # given
    import asyncopation
    from asyncopation.query.contenttypes import aprime_content_types

    # when
    exported = asyncopation.aprime_content_types
    # then
    assert exported is aprime_content_types


def test_the_package_lists_the_helper_in_all():
    # given
    import asyncopation

    # when
    names = asyncopation.__all__
    # then
    assert "aprime_content_types" in names

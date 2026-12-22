"""The single-level prefetch core against Django's `prefetch_related_objects` (ADR-0007 and
ADR-0010 Validation): the same instances, relation caches, fetch modes and peers of the loaded
objects, errors, statements and query counts (#9) from Django, from the core on the sync runner
and from the core on `run_scopeless_core`, on every backend."""

import pytest

from tests.support.prefetch_trio import (
    CASE_NAMES,
    EXPECTED_CACHED,
    EXPECTED_NONE,
    EXPECTED_STATEMENTS,
    SUCCEEDING_CASES,
    batch_size_trio,
    cached_none_count,
    cached_relation_count,
    evaluate_trio,
    expected_kind,
    outcome_kind,
    prefetch_trio,
)


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_the_prefetch_core_on_both_runners_matches_django(async_env, name):
    # when
    trio = await prefetch_trio(name)
    # then
    assert trio.sync_runner == trio.django
    assert trio.async_runner == trio.django


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_the_prefetch_core_on_both_runners_runs_django_s_statements(async_env, name):
    # when
    trio = await prefetch_trio(name)
    # then: the same SQL and parameters, and as many queries per alias on each side (#9)
    assert trio.sync_statements == trio.django_statements
    assert trio.async_statements == trio.django_statements
    assert trio.queries == (trio.queries[0],) * 3


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_django_runs_the_expected_statements_in_each_prefetch_trio_case(async_env, name):
    # when
    trio = await prefetch_trio(name)
    # then: a case that queries runs one statement, so equal empty runs cannot pass
    assert len(trio.django_statements) == EXPECTED_STATEMENTS[name]
    assert trio.queries[0] == (("default", EXPECTED_STATEMENTS[name]),)


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_django_fails_only_the_invalid_lookups_of_the_prefetch_trio(async_env, name):
    # when
    trio = await prefetch_trio(name)
    # then
    assert outcome_kind(trio.django) == expected_kind(name)


@pytest.mark.parametrize("name", SUCCEEDING_CASES)
async def test_django_s_prefetch_caches_the_relation_in_each_trio_case(async_env, name):
    # when
    trio = await prefetch_trio(name)
    # then: Django's state (which both runners must equal) describes the loaded instances
    assert cached_relation_count(name, trio.django) == EXPECTED_CACHED[name]


@pytest.mark.parametrize("name", list(EXPECTED_NONE))
async def test_django_s_prefetch_caches_none_for_dangling_and_missing_relations(async_env, name):
    # when
    trio = await prefetch_trio(name)
    # then
    assert cached_none_count(name, trio.django) == EXPECTED_NONE[name]


@pytest.mark.parametrize("name", ["book-pk", "two-fields", "no-field"])
@pytest.mark.parametrize("count", [1, 70_000])
async def test_a_batch_size_request_is_answered_like_django_on_both_runners(async_env, name, count):
    # when
    trio = await batch_size_trio(name, count)
    # then
    assert trio.sync_runner == trio.django
    assert trio.async_runner == trio.django


@pytest.mark.parametrize("name", ["book-pk", "two-fields", "no-field"])
@pytest.mark.parametrize("count", [1, 70_000])
async def test_a_batch_size_request_runs_no_query_on_any_side(async_env, name, count):
    # when
    trio = await batch_size_trio(name, count)
    # then
    assert trio.queries == ((("default", 0),),) * 3


@pytest.mark.parametrize(
    "name", ["instances", "values", "values-list", "values-list-flat", "empty"]
)
async def test_an_evaluate_request_is_answered_like_django_on_both_runners(async_env, name):
    # when
    trio = await evaluate_trio(name)
    # then
    assert trio.sync_runner == trio.django
    assert trio.async_runner == trio.django


@pytest.mark.parametrize("name", ["instances", "values", "values-list", "values-list-flat"])
async def test_an_evaluate_request_runs_one_query_like_django_on_both_runners(async_env, name):
    # when
    trio = await evaluate_trio(name)
    # then
    assert trio.queries == ((("default", 1),),) * 3


async def test_an_evaluate_request_of_an_empty_queryset_runs_no_query_on_any_side(async_env):
    # when
    trio = await evaluate_trio("empty")
    # then
    assert trio.queries == ((("default", 0),),) * 3

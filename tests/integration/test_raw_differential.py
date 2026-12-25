"""`aq(qs).raw()` answers what Django's `raw()` answers on every backend (#130, ADR-0022)."""

import pytest

from tests.support.raw import (
    CASES,
    ROWS,
    compared,
    deferred_column,
    entries,
    evaluated_at_once,
    evaluated_twice,
    peers_of_a_raw_query,
)


@pytest.mark.parametrize("name", list(CASES))
async def test_a_raw_query_answers_as_django(async_env, name):
    # when
    ours, django = await compared(name)
    # then
    assert ours.error == django.error
    assert ours.rows == django.rows
    assert ours.statements == django.statements


@pytest.mark.parametrize("name", list(ROWS))
async def test_the_cases_with_rows_find_some(async_env, name):
    # when
    ours, _ = await compared(name)
    # then: the comparison above is not vacuous
    assert ours.rows


async def test_every_way_to_a_raw_query_answers_the_same_rows(async_env):
    # when
    found = await entries()
    # then
    assert found == dict.fromkeys(found, found["django"])


async def test_the_rows_of_a_raw_query_are_peers_that_never_query_implicitly(async_env):
    # when
    blocked, statements, errors = await peers_of_a_raw_query()
    # then
    assert (blocked, statements, errors) == ("FieldFetchBlocked", 1, {"read"})


async def test_a_column_the_statement_left_out_is_deferred(async_env):
    # when
    blocked, loaded = await deferred_column()
    # then
    assert (blocked, loaded) == ("FieldFetchBlocked", True)


async def test_a_second_alist_runs_no_statement(async_env):
    # when
    same, statements = await evaluated_twice()
    # then
    assert (same, statements) == (True, 1)


async def test_concurrent_evaluations_share_their_objects(async_env):
    # when / then
    assert await evaluated_at_once()

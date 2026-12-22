"""``prefetch_related`` through ``aq(qs).alist()`` against the sync ORM (#17, ADR-0010 Decision 6):
the same rows, relation caches, prefetched lists, ``to_attr`` values, errors and statements, on every
backend."""

import pytest
from hypothesis import given

from tests.support.prefetch_related import (
    CASE_NAMES,
    CASES,
    DEFERRED,
    DEFERRED_NAMES,
    ENTRY_POINT_NAMES,
    FETCH_NAMES,
    INVALID,
    INVALID_NAMES,
    authors,
    compared,
    entry_point,
    fetched,
    lookup_lists,
)


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_a_prefetch_loads_what_the_sync_orm_loads(async_env, name):
    # when
    outcome = await compared(CASES[name][0])
    # then
    assert outcome.ours.error is None
    assert outcome.ours.rows == outcome.django.rows


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_a_prefetch_runs_the_statements_of_the_sync_orm(async_env, name):
    # when
    outcome = await compared(CASES[name][0])
    # then
    assert outcome.ours.statements == outcome.django.statements
    assert len(outcome.django.statements) == CASES[name][1]


@pytest.mark.parametrize("name", INVALID_NAMES)
async def test_an_invalid_lookup_fails_as_in_the_sync_orm(async_env, name):
    # when
    outcome = await compared(INVALID[name][0])
    # then
    assert outcome.ours == outcome.django
    assert outcome.error_type == INVALID[name][1]
    assert len(outcome.django.statements) == INVALID[name][2]


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_every_object_a_prefetch_loads_raises_on_an_implicit_query(async_env, name):
    # when
    outcome = await compared(CASES[name][0])
    # then: ADR-0010 Decision 1, for the prefetched objects too (none: rows that are no instances)
    assert outcome.modes <= {"FetchRaisePeers"}


@pytest.mark.parametrize("name", ENTRY_POINT_NAMES)
async def test_every_entry_point_runs_the_lookups(async_env, name):
    # when
    django, ours = await entry_point(name)
    # then
    assert ours == django


@pytest.mark.parametrize("name", DEFERRED_NAMES)
async def test_deferred_keys_are_loaded_in_one_query_per_level(async_env, name):
    # when
    outcome = await compared(DEFERRED[name][0])
    # then: Django runs one query per instance (its default fetch mode); the rows are the same
    assert outcome.ours.error is None
    assert outcome.ours.rows == outcome.django.rows
    assert len(outcome.ours.statements) == DEFERRED[name][1]


@given(lookups=lookup_lists())
async def test_any_list_of_lookups_loads_and_queries_as_the_sync_orm(async_env, lookups):
    # when
    outcome = await compared(lambda: authors(*lookups))
    # then
    assert outcome.ours == outcome.django


@pytest.mark.parametrize("name", FETCH_NAMES)
async def test_afetch_runs_the_lookups_of_a_base_manager_as_the_sync_orm(async_env, name):
    # when
    django, ours = await fetched(name)
    # then
    assert ours == django

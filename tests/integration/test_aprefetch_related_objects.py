"""``aprefetch_related_objects()`` against Django's ``prefetch_related_objects()`` (#131): the same
relation caches, prefetched lists, ``to_attr`` values, errors and statements, on rows that either ORM loaded."""

from typing import Any

import pytest

from asyncopation import SyncEvaluationError, aprefetch_related_objects, aq
from harness.catalog.models import Author
from tests.support.prefetch_related import (
    CASE_NAMES,
    CASES,
    DEFERRED,
    DEFERRED_NAMES,
    INVALID,
    INVALID_NAMES,
    objects_compared,
    objects_in_a_block,
    objects_of,
    objects_twice,
)

LOADED_BY = pytest.mark.parametrize("loaded_by", ["django", "aq"])


@LOADED_BY
@pytest.mark.parametrize("name", CASE_NAMES)
async def test_the_objects_and_statements_are_django_s(async_env, name, loaded_by):
    # when
    outcome = await objects_compared(CASES[name][0], loaded_by)
    # then: one statement less than the QuerySet, whose own rows are there already
    assert outcome.ours == outcome.django
    assert outcome.django.error is None
    assert len(outcome.django.statements) == CASES[name][1] - 1


@LOADED_BY
@pytest.mark.parametrize("name", CASE_NAMES)
async def test_every_object_it_loads_raises_on_an_implicit_query(async_env, name, loaded_by):
    # when
    outcome = await objects_compared(CASES[name][0], loaded_by)
    # then
    assert outcome.modes <= {"FetchRaisePeers"}


@LOADED_BY
@pytest.mark.parametrize("name", INVALID_NAMES)
async def test_an_invalid_lookup_fails_as_in_django(async_env, name, loaded_by):
    # when
    outcome = await objects_compared(INVALID[name][0], loaded_by)
    # then
    assert outcome.ours == outcome.django
    assert outcome.error_type == INVALID[name][1]


@LOADED_BY
@pytest.mark.parametrize("name", DEFERRED_NAMES)
async def test_deferred_keys_are_loaded_in_one_query_per_level(async_env, name, loaded_by):
    # when
    outcome = await objects_compared(DEFERRED[name][0], loaded_by)
    # then
    assert outcome.ours.rows == outcome.django.rows
    assert len(outcome.ours.statements) == DEFERRED[name][1] - 1


async def test_what_is_loaded_already_costs_no_query(async_env):
    # when
    first, second = await objects_twice()
    # then
    assert (first, second) == (3, 0)


@pytest.mark.parametrize("nothing", [[], (), None])
async def test_no_instances_cost_no_query(async_env, nothing):
    # when
    result, statements = await objects_of(nothing)
    # then
    assert result is None
    assert statements == 0


async def test_it_reads_on_the_connection_of_the_open_block(writable_db, async_env):
    # when
    inside, outside = await objects_in_a_block()
    # then
    assert inside == ["changed"]
    assert "changed" not in outside


async def test_a_queryset_that_is_not_evaluated_is_refused(async_env):
    # given
    queryset: Any = aq(Author.objects.all())
    # when / then
    with pytest.raises(SyncEvaluationError):
        await aprefetch_related_objects(queryset, "books")

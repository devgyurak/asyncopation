"""`aprefetch_related_objects()` on a recording driver: what it takes as the objects, and the mode of what it
loads (#131, ADR-0010 Decisions 3 and 6)."""

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldFetchBlocked  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation import SyncEvaluationError, aprefetch_related_objects
from tests.support.engine.prefetching_objects import (
    CONTAINERS,
    LAZY,
    books_of,
    through_a_cached_target,
)


@pytest.mark.parametrize("container", list(CONTAINERS))
async def test_it_takes_what_django_iterates(compile_env, related_managers, container):
    # when
    books, modes = await books_of(compile_env, container)
    # then
    assert books == {10: [1, 3], 11: [2]}
    assert modes == {"FetchRaisePeers"}


@pytest.mark.parametrize("lazy", list(LAZY))
async def test_it_refuses_a_queryset_that_would_be_read_synchronously(compile_env, lazy):
    # given
    queryset = LAZY[lazy]()
    # when / then
    with pytest.raises(SyncEvaluationError, match=r"pass the list that `await aq\(qs\).alist\(\)`"):
        await aprefetch_related_objects(queryset, "books")
    assert compile_env.default.statement_calls == 0


async def test_the_way_through_a_cached_generic_target_loads_its_content_type_first(compile_env):
    # when: Django's check of the cached target would look it up synchronously
    author_pk, statements = await through_a_cached_target(compile_env)
    # then
    assert (author_pk, statements) == (10, 1)


async def test_a_cached_generic_target_without_a_content_type_row_raises(compile_env):
    # when / then: Django would write the row
    with pytest.raises(ContentType.DoesNotExist):
        await through_a_cached_target(compile_env, rows=())


@pytest.mark.parametrize("state", ["stale", "deferred-type"])
async def test_a_cached_generic_target_that_must_be_loaded_again_raises(compile_env, state):
    # when / then: Django's descriptor reads it in the mode of the instance
    with pytest.raises(FieldFetchBlocked):
        await through_a_cached_target(compile_env, state)

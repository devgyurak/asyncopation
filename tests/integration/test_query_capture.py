"""ADR-0005 integration Validation item (#9): `assert_num_queries` counts equal Django's
`assertNumQueries` for an atomic block with savepoints. Until `async_atomic` (#19) the async side
makes the calls of Django's nested `atomic()` blocks itself (`tests.support.capture.parity`)."""

import pytest

from tests.support.capture.parity import asserted_with_django_count, parity, sync_orm_captured

ENDINGS = pytest.mark.parametrize("rolled_back", [False, True], ids=["commit", "rollback"])


@ENDINGS
async def test_the_count_of_an_atomic_block_with_savepoints_equals_django(async_env, rolled_back):
    # when
    result = await parity(rolled_back=rolled_back)
    # then
    assert result.async_count == result.sync_count == 10


@ENDINGS
async def test_the_captured_statement_types_follow_django_in_order(async_env, rolled_back):
    # when
    result = await parity(rolled_back=rolled_back)
    # then
    assert result.async_shapes == result.sync_shapes


@ENDINGS
async def test_assert_num_queries_with_django_count_passes(async_env, rolled_back):
    # when
    error = await asserted_with_django_count(rolled_back=rolled_back)
    # then
    assert error is None


async def test_the_sync_orm_run_in_a_thread_is_not_captured(async_env):
    # when: `Book.objects.count()` through `sync_to_async` inside the capture
    captured = await sync_orm_captured()
    # then
    assert captured.count > 0
    assert len(captured.capture) == 0

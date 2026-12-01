"""ADR-0005 integration Validation item (#9): `assert_num_queries` counts equal Django's
`assertNumQueries` for an atomic block with savepoints, run with `async_atomic` and, for the
executor's own control calls, on a pinned executor (`tests.support.capture.parity`)."""

import pytest

from tests.support.capture.parity import (
    REFUSED_CALLS,
    SCRIPT_FORMS,
    asserted_with_django_count,
    in_an_outer_transaction,
    parity,
    refused_in_a_marked_transaction,
    sync_orm_captured,
)

ENDINGS = pytest.mark.parametrize("rolled_back", [False, True], ids=["commit", "rollback"])
IN_EACH_FORM = pytest.mark.parametrize("form", SCRIPT_FORMS)


@IN_EACH_FORM
@ENDINGS
async def test_the_count_of_an_atomic_block_with_savepoints_equals_django(
    async_env, form, rolled_back
):
    # when
    result = await parity(form, rolled_back=rolled_back)
    # then
    assert result.async_count == result.sync_count == 10


@IN_EACH_FORM
@ENDINGS
async def test_the_captured_statement_types_follow_django_in_order(async_env, form, rolled_back):
    # when
    result = await parity(form, rolled_back=rolled_back)
    # then
    assert result.async_shapes == result.sync_shapes


@IN_EACH_FORM
@ENDINGS
async def test_assert_num_queries_with_django_count_passes(async_env, form, rolled_back):
    # when
    error = await asserted_with_django_count(form, rolled_back=rolled_back)
    # then
    assert error is None


async def test_the_sync_orm_run_in_a_thread_is_not_captured(async_env):
    # when: `Book.objects.count()` through `sync_to_async` inside the capture
    captured = await sync_orm_captured()
    # then
    assert captured.count > 0
    assert len(captured.capture) == 0


@pytest.mark.parametrize("call", REFUSED_CALLS)
async def test_a_call_in_a_transaction_marked_for_rollback_is_refused_on_both_sides(
    async_env, call
):
    # when: a read, a stream or a savepoint call after a nested block without a savepoint raised
    result = await refused_in_a_marked_transaction(call)
    # then
    assert result.sync_error == result.async_error == "TransactionManagementError"


@pytest.mark.parametrize("call", REFUSED_CALLS)
async def test_a_call_refused_in_a_marked_transaction_is_counted_by_django_only(async_env, call):
    # when: a read, a stream or a savepoint call after a nested block without a savepoint raised
    result = await refused_in_a_marked_transaction(call)
    # then: Django logs the refused call; async_atomic refuses it before any event (ADR-0011 D8)
    assert result.sync_count == 3
    assert result.async_shapes == ["BEGIN", "ROLLBACK"]


@pytest.mark.parametrize(
    ("rolled_back", "counts"), [(False, (3, 3)), (True, (4, 3))], ids=["commit", "rollback"]
)
async def test_a_sync_atomic_in_a_test_case_transaction_is_a_savepoint(
    async_env, rolled_back, counts
):
    # when: Django's block runs inside an outer transaction, as in a `TestCase`
    result = await in_an_outer_transaction(rolled_back=rolled_back)
    # then: SAVEPOINT / ROLLBACK TO / RELEASE against BEGIN / ROLLBACK when the block rolls back
    assert (result.sync_count, result.async_count) == counts

"""The write cores inside `async_atomic` on the live database (ADR-0013 Decision 7): a failing
`update()` marks the transaction as Django's `mark_for_rollback_on_error` does (the rollback mark,
`rollback_exc`, the next statement refused), and a `gather` child's `ConcurrentQueryError` never
marks its parent's transaction."""

import pytest

from asyncopation import ConcurrentQueryError
from harness.seed import EXPECTED_COUNTS
from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.engine.live_writes import SHAPES, compare_marks, gathered_in_a_block

pytestmark = XFAIL_UNTIL_ASYNCMY


@pytest.mark.parametrize("shape", SHAPES)
async def test_a_failing_update_in_a_block_leaves_django_s_rollback_mark(write_env, shape):
    # when
    pair = await compare_marks(shape)
    # then: the error caught, the mark, the next statement refused or not, the data rolled back
    assert pair.ours.shape == pair.django.shape


@pytest.mark.parametrize("shape", ["direct", "nested-no-savepoint"])
async def test_a_failing_update_marks_the_transaction_with_its_own_error(write_env, shape):
    # when
    pair = await compare_marks(shape)
    # then
    assert pair.ours.caught == "IntegrityError"
    assert (pair.ours.needs_rollback, pair.ours.rollback_exc_is_caught) == (True, True)
    assert (pair.django.needs_rollback, pair.django.rollback_exc_is_caught) == (True, True)


@pytest.mark.parametrize("shape", ["direct", "nested-no-savepoint"])
async def test_a_statement_after_the_marked_failure_is_refused(write_env, shape):
    # when
    pair = await compare_marks(shape)
    # then
    assert pair.ours.refused == pair.django.refused == "TransactionManagementError"


@pytest.mark.parametrize(
    ("shape", "exit_error"),
    [
        ("direct", "TransactionManagementError"),
        ("nested-no-savepoint", "TransactionManagementError"),
        ("nested-savepoint", None),
    ],
)
async def test_a_marked_block_left_without_an_exception_raises_at_its_exit(
    write_env, shape, exit_error
):
    # when
    pair = await compare_marks(shape)
    # then: ADR-0011 Decision 7 (D3), where Django's block rolls back silently
    assert pair.ours.exit_error == exit_error


async def test_gathered_writes_in_a_block_get_concurrent_query_error(write_env):
    # when
    gathered = await gathered_in_a_block()
    # then
    assert gathered.errors == [ConcurrentQueryError.__name__] * 3


async def test_gathered_writes_never_mark_the_parent_s_transaction(write_env):
    # when
    gathered = await gathered_in_a_block()
    # then: the parent goes on and commits; nothing was written
    assert gathered.needs_rollback is False
    assert gathered.later_count == EXPECTED_COUNTS["Comment"]
    assert gathered.exit_error is None
    assert gathered.rows_unchanged is True

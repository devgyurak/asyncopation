"""The rollback gate and D3 on a live database (ADR-0011 Decisions 7 and 8): after a caught
`savepoint=False` failure every read is refused before any event, a `gather` child is refused by
the owner rule first, the exit still rolls back and the block then raises
`TransactionManagementError`; a savepoint rollback clears the mark; a broken executor (a timeout
caught inside the block) ends in D3 too."""

import pytest
from django.db.transaction import TransactionManagementError

from asyncopation import ConcurrentQueryError
from tests.support.transaction.live_gate import (
    GATED_READS,
    merged_failure_then_normal_exit,
    read_after_caught_merged_failure,
    read_after_caught_savepoint_failure,
    second_block_after_a_stopped_commit,
    timeout_caught_inside_block,
)
from tests.support.transaction.live_sql import cause_of

BROKEN_MESSAGE = (
    "An error occurred in the current transaction. You can't execute queries until the end of "
    "the 'atomic' block."
)
D3_MESSAGE = (
    "The atomic block ended without an exception, but an earlier error marked its transaction "
    "for rollback; its changes were not committed."
)


# --------------------------------------------------------------------------- the gate
async def test_a_caught_merged_failure_marks_the_transaction_for_rollback(table):
    # when
    outcome = await read_after_caught_merged_failure("fetch_all", table)
    # then
    assert outcome.needs_rollback is True


@pytest.mark.parametrize("kind", GATED_READS)
async def test_a_read_in_a_marked_block_raises_transaction_management_error(table, kind):
    # when
    outcome = await read_after_caught_merged_failure(kind, table)
    # then
    assert isinstance(outcome.refused, TransactionManagementError)
    assert str(outcome.refused) == BROKEN_MESSAGE


@pytest.mark.parametrize("kind", GATED_READS)
async def test_the_refused_read_is_raised_from_the_inner_exception(table, kind):
    # when
    outcome = await read_after_caught_merged_failure(kind, table)
    # then
    assert outcome.inner is not None
    assert cause_of(outcome.refused) is outcome.inner


@pytest.mark.parametrize("kind", GATED_READS)
async def test_the_refused_read_emits_no_event(table, kind):
    # when
    outcome = await read_after_caught_merged_failure(kind, table)
    # then
    assert isinstance(outcome.refused, TransactionManagementError)  # refused by the gate
    assert outcome.refused_events == 0


@pytest.mark.parametrize("kind", GATED_READS)
async def test_a_gather_child_reading_in_a_marked_block_gets_concurrent_query_error(table, kind):
    # when
    outcome = await read_after_caught_merged_failure(kind, table)
    # then
    assert isinstance(outcome.child, ConcurrentQueryError)


async def test_the_marked_block_still_begins_and_rolls_back(table):
    # when
    outcome = await read_after_caught_merged_failure("fetch_all", table)
    # then
    assert outcome.controls == ["BEGIN", "ROLLBACK"]


async def test_the_marked_block_commits_nothing(table):
    # when
    outcome = await read_after_caught_merged_failure("fetch_all", table)
    # then
    assert outcome.inner is not None  # the inner block failed inside the outer one
    assert outcome.rows == []


async def test_the_marked_block_returns_the_pool_to_its_baseline(table):
    # when
    outcome = await read_after_caught_merged_failure("fetch_all", table)
    # then
    assert outcome.inner is not None  # the inner block failed inside the outer one
    assert outcome.pool_after == outcome.pool_before


async def test_a_marked_savepoint_block_raises_d3_after_rolling_back_to_its_savepoint(table):
    # when
    outcome = await read_after_caught_savepoint_failure(table)
    # then
    assert outcome.marked is True  # the merged failure marked the transaction
    assert isinstance(outcome.savepoint_error, TransactionManagementError)
    assert str(outcome.savepoint_error) == D3_MESSAGE


async def test_a_savepoint_rollback_clears_the_rollback_mark_and_its_exception(table):
    # when
    outcome = await read_after_caught_savepoint_failure(table)
    # then
    assert outcome.marked is True  # the merged failure marked the transaction
    assert (outcome.needs_rollback, outcome.rollback_exc) == (False, None)


async def test_a_statement_after_a_cleared_mark_runs_and_the_outer_block_commits(table):
    # when
    outcome = await read_after_caught_savepoint_failure(table)
    # then
    assert (outcome.query_error, outcome.exit_error) == (None, None)
    assert outcome.rows == ["a", "d"]


# --------------------------------------------------------------------------- D3
@pytest.mark.parametrize("nested", [False, True], ids=["outermost", "nested-with-savepoint"])
async def test_a_marked_block_ending_without_an_exception_raises_d3(table, nested):
    # when
    outcome = await merged_failure_then_normal_exit(table, nested=nested)
    # then
    assert isinstance(outcome.exit_error, TransactionManagementError)
    assert str(outcome.exit_error) == D3_MESSAGE


@pytest.mark.parametrize("nested", [False, True], ids=["outermost", "nested-with-savepoint"])
async def test_the_d3_error_is_raised_from_the_exception_that_marked_the_block(table, nested):
    # when
    outcome = await merged_failure_then_normal_exit(table, nested=nested)
    # then
    assert outcome.inner is not None
    assert cause_of(outcome.exit_error) is outcome.inner


async def test_d3_at_the_outermost_level_rolls_back_and_commits_nothing(table):
    # when
    outcome = await merged_failure_then_normal_exit(table, nested=False)
    # then
    assert outcome.controls == ["BEGIN", "ROLLBACK"]
    assert outcome.rows == []


async def test_d3_at_a_nested_level_rolls_back_its_savepoint_and_then_the_transaction(table):
    # when
    outcome = await merged_failure_then_normal_exit(table, nested=True)
    # then
    assert outcome.controls == [
        "BEGIN",
        "SAVEPOINT sp1",
        "ROLLBACK TO SAVEPOINT sp1",
        "RELEASE SAVEPOINT sp1",
        "ROLLBACK",
    ]
    assert outcome.rows == []


async def test_a_timeout_caught_inside_the_block_ends_in_d3(table):
    # when
    outcome = await timeout_caught_inside_block(table)
    # then
    assert isinstance(outcome.inner, TimeoutError)
    assert isinstance(outcome.exit_error, TransactionManagementError)
    assert str(outcome.exit_error) == D3_MESSAGE


async def test_the_d3_error_of_a_broken_block_has_no_cause(table):
    # when
    outcome = await timeout_caught_inside_block(table)
    # then
    assert isinstance(outcome.inner, TimeoutError)  # the statement timed out in the block
    assert cause_of(outcome.exit_error) is None


async def test_a_broken_block_sends_no_rollback_and_commits_nothing(table):
    # when
    outcome = await timeout_caught_inside_block(table)
    # then
    assert outcome.controls == ["BEGIN"]
    assert outcome.rows == []


async def test_a_broken_block_returns_the_pool_to_its_baseline(table):
    # when
    outcome = await timeout_caught_inside_block(table)
    # then
    assert isinstance(outcome.inner, TimeoutError)  # the statement timed out in the block
    assert outcome.pool_after == outcome.pool_before


# --------------------------------------------------------------------------- a kept state
async def test_a_block_after_a_failed_exit_in_a_raw_pin_is_refused_and_commits_nothing(table):
    # when: the first block's COMMIT never reached the server
    outcome = await second_block_after_a_stopped_commit(table)
    # then: the second block sends nothing, and the pin exit rolls the first one back
    assert type(outcome.error) is TransactionManagementError
    assert outcome.error.__cause__ is outcome.first_error
    assert outcome.controls == []
    assert outcome.committed == []
    assert outcome.pool == outcome.baseline

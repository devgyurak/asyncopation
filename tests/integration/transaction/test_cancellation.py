"""Cancellation of `async_atomic` blocks (ADR-0011 Decision 11): the cancellation propagates, no
commit hook runs (unless the cancellation hit a hook after the COMMIT), and the pool statistics
return to their baseline. The cancellation points are gates on the PostgreSQL driver's calls
(`tests/support/transaction/live_cancel.py`), not clocks."""

import pytest

from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.transaction.live_cancel import BEFORE_COMMIT, CANCEL_POINTS, cancel_block
from tests.support.transaction.live_sql import SLEEP_SQL

pytestmark = XFAIL_UNTIL_ASYNCMY


@pytest.mark.parametrize("point", CANCEL_POINTS)
async def test_the_cancellation_point_is_reached(table, point):
    # when
    outcome = await cancel_block(point, table)
    # then
    assert outcome.reached is True


@pytest.mark.parametrize("point", CANCEL_POINTS)
async def test_a_cancelled_block_propagates_the_cancellation(table, point):
    # when
    outcome = await cancel_block(point, table)
    # then
    assert (outcome.cancelled, outcome.error) == (True, None)


@pytest.mark.parametrize("point", CANCEL_POINTS)
async def test_a_cancelled_block_returns_the_pool_to_its_baseline(table, point):
    # when
    outcome = await cancel_block(point, table)
    # then
    assert outcome.reached is True  # the scenario got to its cancellation point
    assert outcome.pool_after == outcome.pool_before


@pytest.mark.parametrize("point", [*BEFORE_COMMIT, "during-commit"])
async def test_a_block_cancelled_before_its_commit_returned_runs_no_hook(table, point):
    # when
    outcome = await cancel_block(point, table)
    # then
    assert outcome.reached is True  # the scenario got to its cancellation point
    assert outcome.ran == []


@pytest.mark.parametrize("point", BEFORE_COMMIT)
async def test_a_block_cancelled_before_its_commit_commits_nothing(table, point):
    # when
    outcome = await cancel_block(point, table)
    # then
    assert outcome.reached is True  # the scenario got to its cancellation point
    assert outcome.rows == []


@pytest.mark.parametrize(
    ("point", "expected"),
    [
        pytest.param("mid-statement", ["BEGIN"], id="mid-statement-sends-nothing-more"),
        pytest.param("between-statements", ["BEGIN", "ROLLBACK"], id="between-statements"),
        pytest.param(
            "second-cancel-during-rollback", ["BEGIN", "ROLLBACK"], id="second-cancel-in-rollback"
        ),
        pytest.param("during-begin", ["BEGIN"], id="during-begin"),
        pytest.param("during-savepoint", ["BEGIN", "SAVEPOINT sp1"], id="during-savepoint"),
        pytest.param("during-commit", ["BEGIN", "COMMIT"], id="during-commit"),
        pytest.param("during-hook", ["BEGIN", "COMMIT"], id="during-hook"),
    ],
)
async def test_a_cancelled_block_sends_only_the_expected_control_statements(table, point, expected):
    # when
    outcome = await cancel_block(point, table)
    # then
    assert outcome.controls == expected


@pytest.mark.parametrize(
    ("point", "expected"),
    [
        pytest.param("mid-statement", [SLEEP_SQL], id="mid-statement"),
        pytest.param("between-statements", [], id="between-statements"),
        pytest.param("second-cancel-during-rollback", ["ROLLBACK"], id="second-cancel-in-rollback"),
        pytest.param("during-begin", ["BEGIN"], id="during-begin"),
        pytest.param("during-savepoint", ["SAVEPOINT sp1"], id="during-savepoint"),
        pytest.param("during-commit", ["COMMIT"], id="during-commit"),
        pytest.param("during-hook", [], id="during-hook"),
    ],
)
async def test_the_cancellation_interrupts_only_the_statement_of_its_point(table, point, expected):
    # when
    outcome = await cancel_block(point, table)
    # then
    assert outcome.cancelled_statements == expected


async def test_a_cancellation_during_a_hook_keeps_the_committed_rows(table):
    # when
    outcome = await cancel_block("during-hook", table)
    # then
    assert outcome.rows == ["a"]


async def test_a_cancellation_during_a_hook_drops_the_remaining_hooks(table):
    # when
    outcome = await cancel_block("during-hook", table)
    # then
    assert outcome.reached is True  # the scenario got to its cancellation point
    assert outcome.ran == []

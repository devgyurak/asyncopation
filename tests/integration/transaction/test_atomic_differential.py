"""`async_atomic` against Django's sync `transaction.atomic` on a scratch table (ADR-0011
Validation): the same scenario gives the same committed rows, hook order, transaction-control
statements, query count (#9) and error - except where ADR-0011 D3 diverges on purpose."""

import pytest

from tests.support.transaction.live_scenarios import (
    D3_SCENARIOS,
    SAME_ERROR_SCENARIOS,
    SCENARIOS,
    atomic_differential,
)

ALL = sorted(SCENARIOS)


@pytest.mark.parametrize("name", ALL)
async def test_async_atomic_commits_the_same_rows_as_sync_atomic(table, name):
    # when
    result = await atomic_differential(name, table)
    # then
    assert result.async_.rows == result.sync.rows


@pytest.mark.parametrize("name", ALL)
async def test_async_atomic_runs_the_same_hooks_in_the_same_order_as_sync_atomic(table, name):
    # when
    result = await atomic_differential(name, table)
    # then
    assert result.async_.hooks == result.sync.hooks


@pytest.mark.parametrize("name", ALL)
async def test_async_atomic_sends_the_same_transaction_statements_as_sync_atomic(table, name):
    # when
    result = await atomic_differential(name, table)
    # then
    assert result.async_.controls == result.sync.controls


@pytest.mark.parametrize("name", ALL)
async def test_async_atomic_runs_as_many_queries_as_sync_atomic(table, name):
    # when
    result = await atomic_differential(name, table)
    # then
    assert result.async_.queries == result.sync.queries


async def test_an_empty_async_atomic_block_counts_begin_and_commit_like_sync(table):
    # when
    result = await atomic_differential("empty-block", table)
    # then
    assert result.sync.queries == (("default", 2),)
    assert result.async_.queries == result.sync.queries


async def test_a_caught_nested_failure_counts_every_statement_like_sync(table):
    # when: BEGIN, INSERT, SAVEPOINT, INSERT, ROLLBACK TO, RELEASE, INSERT, COMMIT
    result = await atomic_differential("nested-failure-caught", table)
    # then
    assert result.sync.queries == (("default", 8),)
    assert result.async_.queries == result.sync.queries


@pytest.mark.parametrize("name", SAME_ERROR_SCENARIOS)
async def test_async_atomic_raises_what_sync_atomic_raises(table, name):
    # when
    result = await atomic_differential(name, table)
    # then
    assert result.async_.error == result.sync.error


@pytest.mark.parametrize("name", D3_SCENARIOS)
async def test_marked_block_ending_without_an_exception_raises_where_django_is_silent(table, name):
    # when
    result = await atomic_differential(name, table)
    # then
    assert (result.sync.error, result.async_.error) == (None, "TransactionManagementError")


async def test_nested_failure_caught_keeps_the_outer_rows_and_hooks(table):
    # when
    result = await atomic_differential("nested-failure-caught", table)
    # then
    assert (result.async_.rows, result.async_.hooks) == (["a", "c"], ["h1", "h3"])


async def test_nested_failure_caught_rolls_back_to_and_releases_its_savepoint(table):
    # when
    result = await atomic_differential("nested-failure-caught", table)
    # then
    assert result.async_.controls == [
        "BEGIN",
        "SAVEPOINT sp1",
        "ROLLBACK TO SAVEPOINT sp1",
        "RELEASE SAVEPOINT sp1",
        "COMMIT",
    ]


async def test_an_empty_block_begins_and_commits(table):
    # when
    result = await atomic_differential("empty-block", table)
    # then
    assert result.async_.controls == ["BEGIN", "COMMIT"]


async def test_hooks_of_a_rolled_back_savepoint_and_of_its_nested_blocks_are_dropped(table):
    # when
    result = await atomic_differential("hooks-in-rolled-back-savepoint", table)
    # then
    assert result.async_.hooks == ["h1", "h4", "h5"]


async def test_nested_duplicate_key_caught_keeps_the_outer_rows_and_hooks(table):
    # when
    result = await atomic_differential("nested-duplicate-key-caught", table)
    # then
    assert (result.async_.rows, result.async_.hooks, result.async_.error) == (
        ["a", "b"],
        ["h1", "h3"],
        None,
    )

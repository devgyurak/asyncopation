"""Commit hooks and concurrent use of `async_atomic` (ADR-0011 Decisions 5 and 10)."""

import pytest

from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.transaction.live_hooks import (
    HookError,
    decorated_function_in_concurrent_tasks,
    hook_messages,
    hook_that_queries,
    non_robust_failure_in_block,
    on_commit_inside_a_hook,
    robust_failure_in_block,
    robust_failure_outside_block,
    shared_instance_in_concurrent_tasks,
    shared_instance_nested_in_one_task,
)

pytestmark = XFAIL_UNTIL_ASYNCMY

KINDS = pytest.mark.parametrize("kind", ["sync", "async"])
NAMED_KINDS = pytest.mark.parametrize(
    ("kind", "name"), [("sync", "failing_hook"), ("async", "failing_async_hook")]
)
CONCURRENCY = 3


# --------------------------------------------------------------------------- failures
@NAMED_KINDS
async def test_a_robust_hook_failure_is_logged_with_djangos_message(table, caplog, kind, name):
    # when
    await robust_failure_in_block(table, kind)
    # then
    assert hook_messages(caplog.records) == [
        f"Error calling {name} in on_commit() during transaction (hook failed)."
    ]


@KINDS
async def test_the_hooks_after_a_robust_failure_still_run(table, kind):
    # when
    outcome = await robust_failure_in_block(table, kind)
    # then
    assert outcome.block_error is None
    assert outcome.ran == ["before", "after"]
    assert outcome.rows == ["a"]


@NAMED_KINDS
async def test_a_robust_hook_outside_a_block_runs_at_once_and_its_failure_is_logged(
    table, caplog, kind, name
):
    # when
    error = await robust_failure_outside_block(kind)
    # then
    assert error is None
    assert hook_messages(caplog.records) == [f"Error calling {name} in on_commit() (hook failed)."]


@KINDS
async def test_a_non_robust_hook_failure_propagates_from_the_block(table, kind):
    # when
    outcome = await non_robust_failure_in_block(table, kind)
    # then
    assert isinstance(outcome.block_error, HookError)


@KINDS
async def test_a_non_robust_hook_failure_keeps_the_rows_committed(table, kind):
    # when
    outcome = await non_robust_failure_in_block(table, kind)
    # then
    assert outcome.rows == ["a"]


@KINDS
async def test_a_non_robust_hook_failure_drops_the_remaining_hooks(table, kind):
    # when
    outcome = await non_robust_failure_in_block(table, kind)
    # then
    assert outcome.ran == ["before"]


# --------------------------------------------------------------------------- hooks that do I/O
async def test_on_commit_inside_a_hook_runs_at_once(table):
    # when
    outcome = await on_commit_inside_a_hook(table)
    # then
    assert outcome.block_error is None
    assert outcome.ran == ["first", "inner", "first-done", "second"]


async def test_a_hook_that_queries_uses_a_borrowed_connection(table):
    # when
    outcome = await hook_that_queries(table)
    # then
    assert (outcome.block_error, outcome.hook_error) == (None, None)
    assert outcome.pinned is False


async def test_a_hook_that_queries_sees_the_committed_rows(table):
    # when
    outcome = await hook_that_queries(table)
    # then
    assert outcome.seen == ["a"]


# --------------------------------------------------------------------------- concurrency
async def test_one_shared_instance_serves_concurrent_tasks(table):
    # when
    outcome = await shared_instance_in_concurrent_tasks(table, CONCURRENCY)
    # then
    assert outcome.errors == [None, None, None]
    assert outcome.rows == ["t0", "t1", "t2"]
    assert outcome.ran == ["t0", "t1", "t2"]


async def test_concurrent_tasks_sharing_one_instance_use_one_connection_each(table):
    # when
    outcome = await shared_instance_in_concurrent_tasks(table, CONCURRENCY)
    # then
    assert len(set(outcome.pids)) == CONCURRENCY
    assert outcome.peak_in_use == CONCURRENCY


async def test_concurrent_tasks_sharing_one_instance_leave_no_connection_in_use(table):
    # when
    outcome = await shared_instance_in_concurrent_tasks(table, CONCURRENCY)
    # then
    assert (outcome.pool_after.in_use, outcome.pool_after.in_flight) == (0, 0)


async def test_one_instance_nested_in_one_task_opens_a_savepoint(table):
    # when
    outcome = await shared_instance_nested_in_one_task(table)
    # then
    assert outcome.block_error is None
    assert outcome.controls == ["BEGIN", "SAVEPOINT sp1", "RELEASE SAVEPOINT sp1", "COMMIT"]
    assert outcome.rows == ["a", "b"]


async def test_concurrent_calls_of_a_decorated_function_commit_each_call(table):
    # when
    outcome = await decorated_function_in_concurrent_tasks(table, CONCURRENCY)
    # then
    assert outcome.errors == [None, None, None]
    assert outcome.rows == ["t0", "t1", "t2"]
    assert outcome.ran == ["t0", "t1", "t2"]


async def test_concurrent_calls_of_a_decorated_function_use_one_connection_each(table):
    # when
    outcome = await decorated_function_in_concurrent_tasks(table, CONCURRENCY)
    # then
    assert len(set(outcome.pids)) == CONCURRENCY
    assert outcome.peak_in_use == CONCURRENCY

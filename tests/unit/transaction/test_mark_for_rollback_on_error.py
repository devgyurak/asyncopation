"""`mark_for_rollback_on_error(using)` (ADR-0013 Decision 7, ADR-0011 Decision 1 amendment): an
`Exception` leaving it marks the `async_atomic` transaction of the current pinned executor
(`needs_rollback`, `rollback_exc`) only when the current task owns the pin, and always
propagates; a `BaseException` passes through unmarked; it is internal (not exported)."""

import pytest

import asyncopation.transaction
from asyncopation import ConcurrentQueryError
from tests.support.transaction.unit_mark import (
    base_exception_inside_a_block,
    exported_names,
    from_a_gather_child,
    inside_a_block,
    inside_a_nested_block,
    inside_a_raw_pin,
    is_sync_context_manager,
    mark,
    outside_a_block,
)


def test_mark_for_rollback_on_error_is_a_synchronous_context_manager():
    # when
    manager = mark()
    # then
    assert is_sync_context_manager(manager)


def test_mark_for_rollback_on_error_is_not_exported_by_the_transaction_package():
    # when
    names = exported_names()
    # then
    assert "mark_for_rollback_on_error" not in names
    assert not hasattr(asyncopation.transaction, "mark_for_rollback_on_error")


async def test_an_error_inside_a_block_marks_the_block_with_that_error(execenv):
    # given
    error = ValueError("boom")
    # when
    outcome = await inside_a_block(execenv, error)
    # then
    assert outcome.propagated is error
    assert (outcome.needs_rollback, outcome.rollback_exc) == (True, error)


async def test_a_marked_block_left_without_an_exception_raises_at_its_exit(execenv):
    # when
    outcome = await inside_a_block(execenv, ValueError("boom"))
    # then: ADR-0011 Decision 7 (D3)
    assert outcome.exit_error == "TransactionManagementError"


async def test_an_error_inside_a_savepoint_block_marks_the_transaction(execenv):
    # given
    error = ValueError("boom")
    # when
    outcome = await inside_a_nested_block(execenv, error)
    # then
    assert (outcome.propagated, outcome.needs_rollback, outcome.rollback_exc) == (
        error,
        True,
        error,
    )


async def test_no_error_leaves_the_block_unmarked(execenv):
    # when
    outcome = await inside_a_block(execenv, None)
    # then
    assert (outcome.propagated, outcome.needs_rollback, outcome.exit_error) == (None, False, None)


async def test_an_error_outside_a_block_only_propagates(execenv):
    # given
    error = ValueError("boom")
    # when
    outcome = await outside_a_block(execenv, error)
    # then
    assert (outcome.propagated, outcome.exit_error) == (error, None)


async def test_an_error_inside_a_pin_without_a_block_marks_nothing(execenv):
    # given
    error = ValueError("boom")
    # when
    outcome = await inside_a_raw_pin(execenv, error)
    # then: the pinned executor has no transaction state
    assert (outcome.propagated, outcome.needs_rollback) == (error, None)


async def test_a_gather_child_s_concurrent_query_error_propagates_and_never_marks_the_parent(
    execenv,
):
    # when
    outcome = await from_a_gather_child(execenv, "query")
    # then
    assert type(outcome.propagated) is ConcurrentQueryError
    assert (outcome.needs_rollback, outcome.rollback_exc, outcome.exit_error) == (False, None, None)


async def test_a_gather_child_s_own_error_never_marks_the_parent(execenv):
    # when
    outcome = await from_a_gather_child(execenv, "error")
    # then
    assert (type(outcome.propagated), str(outcome.propagated)) == (ValueError, "child failed")
    assert (outcome.needs_rollback, outcome.exit_error) == (False, None)


@pytest.mark.parametrize(
    ("name", "expected"), [("cancelled", "CancelledError"), ("interrupt", "Interrupt")]
)
async def test_a_base_exception_passes_through_unmarked(execenv, name, expected):
    # when
    outcome = await base_exception_inside_a_block(execenv, name)
    # then: read before the block's own exit handles it
    assert type(outcome.propagated).__name__ == expected
    assert (outcome.needs_rollback, outcome.rollback_exc) == (False, None)


async def test_an_error_in_the_mark_of_another_alias_leaves_the_block_unmarked(execenv):
    # given
    error = ValueError("boom")
    # when: the block is on `default`, the mark on `other` (not pinned)
    outcome = await inside_a_block(execenv, error, mark_alias="other")
    # then
    assert outcome.propagated is error
    assert (outcome.needs_rollback, outcome.rollback_exc, outcome.exit_error) == (False, None, None)

"""A failed `async_atomic` entry leaves nothing behind: the transaction slot, the pin and the depth
are restored; a nested entry in a broken transaction sends no SAVEPOINT (ADR-0011 Decisions 5, 7)."""

from django.db.transaction import TransactionManagementError

from tests.support.transaction.unit_entry import (
    begin_failing,
    begin_failing_inside_a_raw_pin,
    nested_entry_in_a_broken_transaction,
    savepoint_failing_on_a_nested_entry,
    second_block_after_an_exit_that_left_its_transaction_open,
)


async def test_a_failed_begin_inside_a_raw_pin_clears_the_transaction_slot(execenv):
    # when
    failed = await begin_failing_inside_a_raw_pin(execenv)
    # then
    assert failed.error is failed.failure
    assert failed.slot_after is None


async def test_a_block_after_a_failed_begin_inside_a_raw_pin_runs_its_hook(execenv):
    # when
    failed = await begin_failing_inside_a_raw_pin(execenv)
    # then
    assert failed.hooks == ["after"]


async def test_a_block_after_an_exit_that_left_its_transaction_open_is_refused(execenv):
    # when: inside a raw pin, the first block's COMMIT fails with an error not the database's
    second = await second_block_after_an_exit_that_left_its_transaction_open(execenv)
    # then: the second block neither begins nor commits the first one's transaction
    assert type(second.error) is TransactionManagementError
    assert second.error.__cause__ is second.failure
    assert second.logged == [("begin", None)]


async def test_a_refused_second_block_restores_the_pin_depth_and_keeps_the_marked_state(execenv):
    # when
    second = await second_block_after_an_exit_that_left_its_transaction_open(execenv)
    # then: a statement of the owner is refused as before
    assert (second.depth, second.kept) == (1, True)
    assert type(second.statement_error) is TransactionManagementError


async def test_a_failed_begin_propagates_and_returns_the_pin(execenv):
    # when
    failed = await begin_failing(execenv)
    # then
    assert failed.error is failed.failure
    assert (failed.in_flight, failed.released) == (0, [True])


async def test_a_failed_nested_savepoint_restores_the_depth_and_the_open_blocks(execenv):
    # when
    failed = await savepoint_failing_on_a_nested_entry(execenv)
    # then
    assert failed.error is failed.failure
    assert (failed.depth, failed.shape) == (1, (1, 0))


async def test_the_outer_block_commits_after_a_failed_nested_savepoint(execenv):
    # when
    failed = await savepoint_failing_on_a_nested_entry(execenv)
    # then: the failed SAVEPOINT never reached the connection
    assert failed.outer_error is None
    assert failed.logged == [("begin", None), ("commit", None)]


async def test_a_nested_entry_in_a_broken_transaction_sends_no_savepoint(execenv):
    # when
    broken = await nested_entry_in_a_broken_transaction(execenv)
    # then
    assert broken.kinds == ["begin", "fetch_all"]


async def test_a_nested_block_of_a_broken_transaction_exiting_normally_raises_the_marked_exit_error(
    execenv,
):
    # when
    broken = await nested_entry_in_a_broken_transaction(execenv)
    # then
    assert type(broken.error) is TransactionManagementError
    assert type(broken.outer_error) is TransactionManagementError

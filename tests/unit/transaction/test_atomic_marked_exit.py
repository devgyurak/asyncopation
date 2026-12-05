"""D3: a block that exits without an exception while its transaction is marked for rollback or
broken does what Django does at that level, then raises `TransactionManagementError`
(ADR-0011 Decision 7)."""

import pytest
from django.db.transaction import TransactionManagementError

from asyncopation.transaction.core import MARKED_EXIT_MESSAGE
from tests.support.transaction.unit_atomic import (
    broken_block_exit,
    exit_error_leaves_the_block_frame_alive,
    nested_marked_exit,
    nested_marked_exit_without_savepoint,
    outermost_marked_exit,
)


async def test_a_marked_outermost_block_exiting_normally_raises_the_marked_exit_error(execenv):
    # when
    marked = await outermost_marked_exit(execenv)
    # then
    assert type(marked.error) is TransactionManagementError
    assert str(marked.error) == MARKED_EXIT_MESSAGE
    assert str(marked.error) == (
        "The atomic block ended without an exception, but an earlier error marked its "
        "transaction for rollback; its changes were not committed."
    )


async def test_the_marked_exit_error_is_raised_from_the_exception_that_marked_the_transaction(
    execenv,
):
    # when
    marked = await outermost_marked_exit(execenv)
    # then
    assert marked.error is not None
    assert marked.error.__cause__ is marked.cause


async def test_a_marked_outermost_block_rolls_back_instead_of_committing(execenv):
    # when
    marked = await outermost_marked_exit(execenv)
    # then
    assert marked.kinds == ["begin", "rollback"]


async def test_the_outermost_marked_exit_error_is_raised_after_the_pin_exited(execenv):
    # when
    marked = await outermost_marked_exit(execenv)
    # then
    assert (marked.inside_pin, marked.in_flight, marked.released) == (False, 0, [True])


async def test_a_marked_nested_block_exiting_normally_raises_the_marked_exit_error(execenv):
    # when
    marked = await nested_marked_exit(execenv)
    # then
    assert type(marked.error) is TransactionManagementError
    assert str(marked.error) == MARKED_EXIT_MESSAGE
    assert marked.error.__cause__ is marked.cause


async def test_a_marked_nested_block_rolls_back_to_its_savepoint_and_the_outer_block_commits(
    execenv,
):
    # when
    marked = await nested_marked_exit(execenv)
    # then
    assert (marked.after, marked.outer_error) == (None, None)
    assert marked.logged == [
        ("begin", None),
        ("savepoint", "s_x1"),
        ("rollback_to_savepoint", "s_x1"),
        ("release_savepoint", "s_x1"),
        ("fetch_all", "SELECT 1"),
        ("commit", None),
    ]


async def test_a_marked_nested_block_without_savepoint_raises_and_leaves_the_outer_block_marked(
    execenv,
):
    # when
    marked = await nested_marked_exit_without_savepoint(execenv)
    # then
    assert type(marked.error) is TransactionManagementError
    assert marked.error.__cause__ is marked.cause
    assert type(marked.outer_error) is TransactionManagementError
    assert marked.outer_error.__cause__ is marked.cause
    assert marked.logged == [("begin", None), ("rollback", None)]


async def test_a_broken_block_exiting_normally_raises_the_marked_exit_error_from_nothing(execenv):
    # when
    error, _kinds = await broken_block_exit(execenv)
    # then
    assert type(error) is TransactionManagementError
    assert str(error) == MARKED_EXIT_MESSAGE
    assert error.__cause__ is None


async def test_a_broken_block_sends_no_closing_statement(execenv):
    # when
    _error, logged_kinds = await broken_block_exit(execenv)
    # then
    assert logged_kinds == ["begin", "fetch_all"]


async def test_a_broken_block_s_marked_exit_error_names_what_broke_it_in_a_note(execenv):
    # when
    error, _kinds = await broken_block_exit(execenv)
    # then
    assert getattr(error, "__notes__", []) == ["the transaction was broken by CancelledError()"]


async def test_a_marked_block_s_exit_error_has_no_note(execenv):
    # when
    marked = await outermost_marked_exit(execenv)
    # then
    assert getattr(marked.error, "__notes__", []) == []


@pytest.mark.parametrize(
    "how",
    [
        "broken",
        "marked",
        "marked-no-cause",
        "gave-up",
        "misordered",
        "commit-lost",
        "release-failed",
        "nested-cancelled",
    ],
)
async def test_the_exit_error_does_not_keep_the_block_s_frame_alive(execenv, monkeypatch, how):
    # when
    alive = await exit_error_leaves_the_block_frame_alive(execenv, monkeypatch, how=how)
    # then
    assert alive is False

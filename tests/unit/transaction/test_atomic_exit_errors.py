"""Errors on the exit path never replace the block's exception; a nested exit that fails with an
exception Django's clauses do not handle marks the transaction (ADR-0011 Decision 9). No error an
exit raises keeps the block's frame alive through a reference cycle (ADR-0011 Decision 7)."""

import asyncio

import pytest
from django.db import InterfaceError
from django.db.transaction import TransactionManagementError

from asyncopation import ConcurrentQueryError
from tests.support.executors.fakes import LostConnection
from tests.support.transaction.unit_atomic import (
    exit_error_leaves_the_block_frame_alive,
    nested_exit_failing_after_a_block_error,
    nested_release_interrupted,
    notes_of,
    outermost_exit_failing_after_a_block_error,
)
from tests.support.transaction.unit_entry import (
    nested_exit_interrupted_after_a_block_error,
    outermost_exit_interrupted_after_a_block_error,
)


async def test_a_failing_outermost_rollback_does_not_replace_the_exception_of_the_block(execenv):
    # when
    failure = await outermost_exit_failing_after_a_block_error(execenv)
    # then
    assert failure.error is failure.block_error


async def test_a_failing_outermost_rollback_is_a_note_on_the_exception_of_the_block(execenv):
    # when
    failure = await outermost_exit_failing_after_a_block_error(execenv)
    # then
    assert len(notes_of(failure.error)) == 1
    assert repr(failure.exit_error) in notes_of(failure.error)[0]


async def test_a_failing_outermost_rollback_still_releases_the_pin(execenv):
    # when
    failure = await outermost_exit_failing_after_a_block_error(execenv)
    # then
    assert failure.in_flight == 0


async def test_a_failing_nested_rollback_to_does_not_replace_the_exception_of_the_block(execenv):
    # when
    failure = await nested_exit_failing_after_a_block_error(execenv)
    # then
    assert failure.error is failure.block_error
    assert len(notes_of(failure.error)) == 1
    assert repr(failure.exit_error) in notes_of(failure.error)[0]


async def test_a_failing_nested_rollback_to_marks_the_transaction_with_the_exit_error(execenv):
    # when
    failure = await nested_exit_failing_after_a_block_error(execenv)
    # then: the next statement of the outer block is refused, raised from the exit error
    assert type(failure.after) is TransactionManagementError
    assert failure.after.__cause__ is failure.exit_error


async def test_an_outer_block_marked_by_a_failing_nested_exit_cannot_commit(execenv):
    # when
    failure = await nested_exit_failing_after_a_block_error(execenv)
    # then
    assert type(failure.outer_error) is TransactionManagementError
    assert failure.outer_error.__cause__ is failure.exit_error
    assert failure.kinds == ["begin", "savepoint", "rollback"]


async def test_an_interrupted_nested_release_propagates_the_interruption(execenv):
    # when
    interrupted = await nested_release_interrupted(execenv)
    # then
    assert interrupted.error is interrupted.interrupt


async def test_an_interrupted_nested_release_marks_the_transaction_with_the_interruption(execenv):
    # when
    interrupted = await nested_release_interrupted(execenv)
    # then
    assert interrupted.marked == (True, interrupted.interrupt)
    assert type(interrupted.outer_error) is TransactionManagementError


async def test_an_interrupted_outermost_rollback_after_a_block_error_propagates_the_interruption(
    execenv,
):
    # when
    interrupted = await outermost_exit_interrupted_after_a_block_error(execenv)
    # then: a BaseException on the exit path is not a note on the block's exception
    assert interrupted.error is interrupted.interrupt
    assert notes_of(interrupted.block_error) == ()
    assert interrupted.in_flight == 0


async def test_an_interrupted_nested_rollback_to_after_a_block_error_propagates_the_interruption(
    execenv,
):
    # when
    interrupted = await nested_exit_interrupted_after_a_block_error(execenv)
    # then
    assert interrupted.error is interrupted.interrupt
    assert notes_of(interrupted.block_error) == ()
    assert type(interrupted.outer_error) is TransactionManagementError


# (how the exit goes, the error it raises)
EXIT_SHAPES = [
    pytest.param("broken", TransactionManagementError, id="broken"),
    pytest.param("marked", TransactionManagementError, id="marked"),
    pytest.param("marked-no-cause", TransactionManagementError, id="marked-no-cause"),
    pytest.param("gave-up", TransactionManagementError, id="gave-up"),
    pytest.param("misordered", RuntimeError, id="misordered"),
    pytest.param("misordered-rollback-failed", RuntimeError, id="misordered-rollback-failed"),
    pytest.param("commit-lost", LostConnection, id="commit-lost"),
    pytest.param("commit-observer-error", ValueError, id="commit-observer-error"),
    pytest.param("rollback-failed", ValueError, id="rollback-failed"),  # the body's
    pytest.param("release-failed", InterfaceError, id="release-failed"),
    pytest.param("savepoint-rollback-failed", ValueError, id="savepoint-rollback-failed"),
    pytest.param("nested-cancelled", asyncio.CancelledError, id="nested-cancelled"),
    pytest.param("foreign-refused", ConcurrentQueryError, id="foreign-refused"),
]


@pytest.mark.parametrize(("how", "expected"), EXIT_SHAPES)
async def test_the_exit_error_does_not_keep_the_block_s_frame_alive(
    execenv, monkeypatch, how, expected
):
    # when
    frame = await exit_error_leaves_the_block_frame_alive(execenv, monkeypatch, how=how)
    # then
    assert frame.alive is False


@pytest.mark.parametrize(("how", "expected"), EXIT_SHAPES)
async def test_each_exit_shape_raises_its_own_error(execenv, monkeypatch, how, expected):
    # when
    frame = await exit_error_leaves_the_block_frame_alive(execenv, monkeypatch, how=how)
    # then
    assert frame.error_type is expected


async def test_the_exit_that_gave_up_raises_the_wait_bound_error(execenv, monkeypatch):
    # when
    frame = await exit_error_leaves_the_block_frame_alive(execenv, monkeypatch, how="gave-up")
    # then
    assert "did not finish within" in frame.error_text

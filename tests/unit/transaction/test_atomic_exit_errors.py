"""Errors on the exit path never replace the block's exception; a nested exit that fails with an
exception Django's clauses do not handle marks the transaction (ADR-0011 Decision 9). The exit
shapes ADR-0011 Validation lists keep no frame alive through a reference cycle (ADR-0011
Decision 7)."""

import pytest
from django.db.transaction import TransactionManagementError

from tests.support.transaction.unit_atomic import (
    EXIT_HOWS,
    EXIT_PATH_SHAPES,
    EXIT_PATHS,
    EXIT_SHAPES,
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


@pytest.mark.parametrize("how", EXIT_HOWS)
async def test_the_exit_error_does_not_keep_the_block_s_frame_alive(execenv, monkeypatch, how):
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


@pytest.mark.parametrize(("how", "path"), EXIT_PATH_SHAPES)
async def test_each_exit_shape_reaches_its_own_path(execenv, monkeypatch, how, path):
    # when
    frame = await exit_error_leaves_the_block_frame_alive(execenv, monkeypatch, how=how)
    # then: its driver calls, its observer events, and the kind of driver it ran on
    assert frame.path == path


def test_every_exit_shape_names_its_path():
    # when
    named = list(EXIT_PATHS)
    # then
    assert named == EXIT_HOWS


async def test_the_exit_that_gave_up_raises_the_wait_bound_error(execenv, monkeypatch):
    # when
    frame = await exit_error_leaves_the_block_frame_alive(execenv, monkeypatch, how="gave-up")
    # then
    assert "did not finish within" in frame.error_text

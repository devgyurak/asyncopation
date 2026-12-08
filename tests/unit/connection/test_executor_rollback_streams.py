"""How a pinned transaction with streams open ends (ADR-0001 Decision 7, amended 2026-12-01):
on a driver that reports `rollback_discards_open_streams` the outermost ROLLBACK is passed first,
without waiting for a stream close under way in another task, and the streams are closed after
it; a savepoint request or the COMMIT waits for such a close (for at most `STREAM_CLOSE_WAIT`
while the owner is being cancelled); a close error after a failed body does not replace the body's
exception, nor its traceback; the broken-state error is raised from what broke the transaction."""

import asyncio

import pytest
from django.db import ProgrammingError

from asyncopation._django.transaction import TransactionManagementError
from asyncopation.errors import ConcurrentQueryError
from tests.support.executors.fakes import LostConnection
from tests.support.executors.rollback_streams import (
    BodyStop,
    body_error_traceback,
    close_streams_while_another_task_closes,
    close_that_re_raises_the_body_s_exception,
    failed_body_and_failing_close,
    frames_holding_the_wait_bound_error,
    pin_exit_while_another_task_closes,
    pin_exit_whose_stream_close_loses_the_connection,
    rollback_from_another_task,
    rollback_while_another_task_closes,
    rollback_with_an_open_stream,
    stream_closed_by_the_loop_finalizer,
)

# (streams still open, held close released) at BEGIN and at ROLLBACK
ROLLBACK_FIRST = [(0, True), (1, True)]
CLOSE_FIRST = [(0, True), (0, True)]


@pytest.mark.parametrize(
    ("drops", "expected"),
    [(True, ROLLBACK_FIRST), (False, CLOSE_FIRST)],
    ids=["drops-streams", "closes-first"],
)
async def test_the_rollback_order_follows_the_driver_capability(execenv, drops, expected):
    # when
    outcome = await rollback_with_an_open_stream(execenv, drops=drops)
    # then
    assert outcome.at_controls == expected


@pytest.mark.parametrize("drops", [True, False], ids=["drops-streams", "closes-first"])
async def test_a_rollback_with_an_open_stream_ends_the_transaction_and_closes_the_stream(
    execenv, drops
):
    # when
    outcome = await rollback_with_an_open_stream(execenv, drops=drops)
    # then
    assert outcome.error is None
    assert outcome.kinds == ["begin", "stream", "rollback"]
    assert (outcome.broken, outcome.in_transaction) == (False, False)
    assert (outcome.busy_after, outcome.streams_open_after) == (False, 0)


@pytest.mark.parametrize("cancel", ["never", "before"])
async def test_a_rollback_passes_at_once_beside_another_task_s_close(execenv, monkeypatch, cancel):
    # when
    outcome = await rollback_while_another_task_closes(
        execenv, monkeypatch, cancel=cancel, wait=2.0
    )
    # then
    assert outcome.kinds_before_release == ["begin", "stream", "rollback"]
    assert outcome.at_controls[-1] == (1, False)  # passed while the other close still runs
    assert outcome.broken_before_release is False
    assert (outcome.step_error, outcome.closer_error) == (None, None)


async def test_a_rollback_beside_another_task_s_close_ends_the_transaction_without_breaking(
    execenv, monkeypatch
):
    # when
    outcome = await rollback_while_another_task_closes(execenv, monkeypatch, cancel="never")
    # then
    assert (outcome.broken_after_step, outcome.in_transaction_after_step) == (False, False)


async def test_a_rollback_refused_after_a_cancelled_close_keeps_the_cancellation(
    execenv, monkeypatch
):
    # when
    outcome = await rollback_while_another_task_closes(
        execenv, monkeypatch, cancel="during", drops=False
    )
    # then
    assert type(outcome.step_error) is asyncio.CancelledError
    assert "the ROLLBACK also raised ConcurrentQueryError" in " ".join(
        getattr(outcome.step_error, "__notes__", [])
    )


async def test_without_the_capability_a_cancelled_rollback_waits_for_the_close(
    execenv, monkeypatch
):
    # when
    outcome = await rollback_while_another_task_closes(
        execenv, monkeypatch, cancel="before", drops=False
    )
    # then
    assert outcome.kinds_before_release == ["begin", "stream"]
    assert outcome.at_controls[-1] == (0, True)


async def test_closing_streams_in_a_cancelled_task_past_the_bound_ends_the_transaction(
    execenv, monkeypatch
):
    # when
    outcome = await close_streams_while_another_task_closes(execenv, monkeypatch, cancel="before")
    # then
    assert outcome.kinds_before_release == ["begin", "stream", "rollback"]
    assert outcome.broken_before_release is True
    assert type(outcome.step_error) is TransactionManagementError
    assert type(outcome.owner_error) is asyncio.CancelledError


async def test_a_failing_passthrough_past_the_bound_is_a_note_on_the_documented_error(
    execenv, monkeypatch
):
    # when
    outcome = await close_streams_while_another_task_closes(
        execenv, monkeypatch, cancel="before", fail_rollback=True
    )
    # then
    assert type(outcome.step_error) is TransactionManagementError
    assert "did not finish within" in str(outcome.step_error)
    assert "rollback failed" in " ".join(getattr(outcome.step_error, "__notes__", []))
    assert outcome.broken_after_step is True


async def test_the_wait_bound_error_is_not_held_by_the_frame_that_raised_it(execenv, monkeypatch):
    # when
    holders = await frames_holding_the_wait_bound_error(execenv, monkeypatch)
    # then
    assert holders == []  # no cycle keeps the error and its frames until the cyclic GC


async def test_closing_streams_without_a_cancellation_waits_for_the_close(execenv, monkeypatch):
    # when
    outcome = await close_streams_while_another_task_closes(execenv, monkeypatch, cancel="never")
    # then
    assert outcome.kinds_before_release == ["begin", "stream"]
    assert outcome.step_error is None


async def test_the_pin_exit_of_a_cancelled_owner_waits_for_another_task_s_close(
    execenv, monkeypatch
):
    # when
    outcome = await pin_exit_while_another_task_closes(execenv, monkeypatch)
    # then
    assert outcome.kinds_before_release == ["begin", "stream"]
    assert outcome.owner_done_before_release is False
    assert type(outcome.owner_error) is asyncio.CancelledError
    assert outcome.closer_error is None


async def test_a_second_cancellation_ends_the_pin_exit_s_wait_for_another_task_s_close(
    execenv, monkeypatch
):
    # when
    outcome = await pin_exit_while_another_task_closes(execenv, monkeypatch, cancel="twice")
    # then
    assert type(outcome.owner_error) is asyncio.CancelledError
    assert outcome.owner_done_before_release is True  # the pin exit did not wait any longer


async def test_a_close_error_after_a_failed_body_is_a_note_on_the_body_s_exception(execenv):
    # when
    outcome = await failed_body_and_failing_close(
        execenv, body="exception", close_error=ProgrammingError("close failed")
    )
    # then
    assert (type(outcome.error), str(outcome.error)) == (ValueError, "boom")
    assert len(outcome.notes) == 1
    assert "close failed" in outcome.notes[0]
    assert outcome.broken is False


async def test_a_failing_close_leaves_the_body_s_exception_the_traceback_of_a_closed_stream(
    execenv,
):
    # given
    closed = await body_error_traceback(execenv, close_fails=False)
    # when
    failed = await body_error_traceback(execenv, close_fails=True)
    # then: the close error is a note, and the traceback is the one it had at the stream's exit
    assert closed.notes == []
    assert len(failed.notes) == 1
    assert failed.frames == closed.frames
    assert closed.frames[-2:] == ["body", "_raise_the_body_error"]


async def test_a_disconnect_while_closing_after_a_failed_body_breaks_the_transaction(execenv):
    # when
    outcome = await failed_body_and_failing_close(
        execenv, body="exception", close_error=LostConnection("gone")
    )
    # then
    assert type(outcome.error) is ValueError
    assert outcome.broken is True


async def test_a_close_error_while_a_generator_is_closed_propagates_out_of_aclose(execenv):
    # when
    outcome = await failed_body_and_failing_close(
        execenv, body="generator", close_error=ProgrammingError("close failed")
    )
    # then
    assert (type(outcome.error), str(outcome.error)) == (ProgrammingError, "close failed")


async def test_a_cancelled_body_keeps_its_cancellation_when_the_close_fails(execenv):
    # when
    outcome = await failed_body_and_failing_close(
        execenv, body="cancelled", close_error=ProgrammingError("close failed")
    )
    # then
    assert type(outcome.error) is asyncio.CancelledError
    assert len(outcome.notes) == 1


async def test_a_body_s_other_base_exception_wins_over_a_failing_close(execenv):
    # when
    outcome = await failed_body_and_failing_close(
        execenv, body="base", close_error=LostConnection("gone")
    )
    # then
    assert type(outcome.error) is BodyStop


async def test_a_failing_close_is_a_note_on_a_body_s_other_base_exception(execenv):
    # when
    outcome = await failed_body_and_failing_close(
        execenv, body="base", close_error=LostConnection("gone")
    )
    # then
    assert outcome.notes == ["closing the stream also raised LostConnection('gone')"]


async def test_aclose_in_a_cancelling_task_ends_quietly_when_the_close_fails(execenv):
    # when
    outcome = await failed_body_and_failing_close(
        execenv, body="generator-cancelling", close_error=LostConnection("gone")
    )
    # then
    assert outcome.error is None
    assert outcome.broken is True
    assert len(outcome.debug_logs) == 1
    assert "closing a stream from aclose() failed" in outcome.debug_logs[0]


async def test_aclose_in_another_task_ends_quietly_when_the_close_loses_the_connection(execenv):
    # when
    outcome = await failed_body_and_failing_close(
        execenv, body="generator-elsewhere", close_error=LostConnection("gone")
    )
    # then
    assert outcome.error is None  # nobody awaits the task the loop's finalizer runs
    assert outcome.broken is True
    assert len(outcome.debug_logs) == 1


async def test_aclose_in_another_task_raises_a_close_failure_that_broke_nothing(execenv):
    # when
    outcome = await failed_body_and_failing_close(
        execenv, body="generator-elsewhere", close_error=ProgrammingError("close failed")
    )
    # then
    assert (type(outcome.error), str(outcome.error)) == (ProgrammingError, "close failed")
    assert outcome.broken is False


async def test_the_broken_state_error_is_raised_from_the_lost_connection(execenv):
    # when
    outcome = await failed_body_and_failing_close(
        execenv, body="generator-elsewhere", close_error=LostConnection("gone")
    )
    # then
    assert type(outcome.statement_error) is TransactionManagementError
    assert type(outcome.statement_error.__cause__) is LostConnection


async def test_the_pin_exit_forgets_what_broke_the_transaction(execenv):
    # when
    outcome = await failed_body_and_failing_close(
        execenv, body="generator-elsewhere", close_error=LostConnection("gone")
    )
    # then
    assert outcome.broken_by_after_exit is None


async def test_the_first_failure_that_broke_the_transaction_stays_its_cause(execenv, monkeypatch):
    # when
    outcome = await close_streams_while_another_task_closes(
        execenv,
        monkeypatch,
        cancel="lost-then-cancelled",
        wait=2.0,
        close_error=LostConnection("gone"),
    )
    # then
    assert type(outcome.step_error) is asyncio.CancelledError
    assert type(outcome.broken_by_after_step) is LostConnection


async def test_closing_streams_cancelled_during_the_wait_ends_the_transaction_at_once(
    execenv, monkeypatch
):
    # when
    outcome = await close_streams_while_another_task_closes(
        execenv, monkeypatch, cancel="during", wait=2.0
    )
    # then
    assert outcome.kinds_before_release == ["begin", "stream", "rollback"]
    assert type(outcome.step_error) is asyncio.CancelledError
    assert (outcome.broken_after_step, outcome.in_transaction_after_step) == (True, False)


async def test_a_failing_passthrough_during_a_cancellation_is_a_note_on_it(execenv, monkeypatch):
    # when
    outcome = await close_streams_while_another_task_closes(
        execenv, monkeypatch, cancel="during", wait=2.0, fail_rollback=True
    )
    # then
    assert type(outcome.step_error) is asyncio.CancelledError
    assert "rollback failed" in " ".join(getattr(outcome.step_error, "__notes__", []))
    assert outcome.broken_after_step is True


async def test_closing_streams_does_not_pass_anything_once_close_gave_up_on_the_pin(
    execenv, monkeypatch
):
    # when
    outcome = await close_streams_while_another_task_closes(
        execenv, monkeypatch, cancel="before-closed", wait=0.3
    )
    # then
    assert outcome.kinds_before_release == ["begin", "stream"]
    assert type(outcome.step_error) is TransactionManagementError


async def test_closing_streams_in_a_cancelled_task_waits_for_a_close_within_the_bound(
    execenv, monkeypatch
):
    # when
    outcome = await close_streams_while_another_task_closes(
        execenv, monkeypatch, cancel="before", wait=2.0, settle=0.05
    )
    # then
    assert outcome.kinds_before_release == ["begin", "stream"]
    assert (outcome.step_error, outcome.broken_after_step) == (None, False)


async def test_a_second_cancellation_while_closing_streams_ends_the_transaction(
    execenv, monkeypatch
):
    # when
    outcome = await close_streams_while_another_task_closes(
        execenv, monkeypatch, cancel="twice", wait=2.0
    )
    # then
    assert outcome.kinds_before_release == ["begin", "stream", "rollback"]
    assert type(outcome.step_error) is asyncio.CancelledError
    assert (outcome.broken_after_step, outcome.in_transaction_after_step) == (True, False)


async def test_closing_streams_in_a_cancelled_task_outside_a_transaction_is_not_bounded(
    execenv, monkeypatch
):
    # when
    outcome = await close_streams_while_another_task_closes(
        execenv, monkeypatch, cancel="before", begin=False
    )
    # then
    assert outcome.kinds_before_release == ["stream"]
    assert outcome.step_error is None


async def test_closing_streams_after_another_task_s_close_lost_the_connection_sends_nothing(
    execenv, monkeypatch
):
    # when
    outcome = await close_streams_while_another_task_closes(
        execenv, monkeypatch, cancel="never", close_error=LostConnection("gone")
    )
    # then
    assert outcome.step_error is None
    assert outcome.at_controls == [(0, False)]  # BEGIN only: no ROLLBACK was passed
    assert outcome.broken_after_step is True


async def test_the_streams_are_closed_when_the_passthrough_rollback_fails(execenv):
    # when
    outcome = await rollback_with_an_open_stream(execenv, drops=True, fail_rollback=True)
    # then
    assert (type(outcome.error), str(outcome.error)) == (ProgrammingError, "rollback failed")
    assert outcome.streams_open_after == 0


async def test_the_executor_stays_busy_until_its_streams_are_closed_after_the_passthrough(
    execenv,
):
    # when
    outcome = await rollback_with_an_open_stream(execenv, drops=True)
    # then
    assert outcome.busy_at_stream_close == [True]
    assert outcome.busy_after is False


async def test_the_passthrough_rollback_still_refuses_another_task(execenv):
    # when
    error = await rollback_from_another_task(execenv)
    # then
    assert type(error) is ConcurrentQueryError


async def test_a_statement_after_the_bounded_wait_ran_out_reports_the_broken_transaction(
    execenv, monkeypatch
):
    # when
    outcome = await close_streams_while_another_task_closes(
        execenv, monkeypatch, cancel="before", then_statement=True
    )
    # then
    assert type(outcome.statement_error) is TransactionManagementError
    assert "did not finish within" in str(outcome.statement_error.__cause__)


async def test_a_close_that_re_raises_the_body_s_exception_keeps_it_without_a_note(execenv):
    # when
    outcome = await close_that_re_raises_the_body_s_exception(execenv)
    # then
    assert (type(outcome.error), str(outcome.error)) == (ValueError, "boom")
    assert outcome.notes == []


async def test_a_second_cancellation_on_a_broken_executor_passes_nothing_and_stays_a_cancellation(
    execenv, monkeypatch
):
    # when
    outcome = await close_streams_while_another_task_closes(
        execenv, monkeypatch, cancel="twice-broken", wait=2.0
    )
    # then
    assert outcome.kinds_before_release == ["begin", "stream"]
    assert type(outcome.step_error) is asyncio.CancelledError
    assert getattr(outcome.step_error, "__notes__", []) == []


async def test_a_failing_stream_close_after_a_failed_passthrough_is_a_note_on_its_error(execenv):
    # when
    outcome = await rollback_with_an_open_stream(
        execenv, drops=True, fail_rollback=True, close_error=ProgrammingError("close failed")
    )
    # then
    assert (type(outcome.error), str(outcome.error)) == (ProgrammingError, "rollback failed")
    assert "close failed" in " ".join(getattr(outcome.error, "__notes__", []))


async def test_a_failing_stream_close_after_a_cancelled_passthrough_is_a_note_on_the_cancellation(
    execenv,
):
    # when
    outcome = await rollback_with_an_open_stream(
        execenv,
        drops=True,
        rollback_error=asyncio.CancelledError(),
        close_error=ProgrammingError("close failed"),
    )
    # then
    assert type(outcome.error) is asyncio.CancelledError
    assert "close failed" in " ".join(getattr(outcome.error, "__notes__", []))


async def test_aclose_in_the_owner_task_raises_a_close_that_lost_the_connection(execenv):
    # when
    outcome = await failed_body_and_failing_close(
        execenv, body="generator", close_error=LostConnection("gone")
    )
    # then
    assert type(outcome.error) is LostConnection
    assert outcome.broken is True


async def test_the_loop_finalizer_s_close_that_breaks_the_transaction_reaches_no_handler(execenv):
    # when
    outcome = await stream_closed_by_the_loop_finalizer(
        execenv, close_error=LostConnection("gone"), begin=True
    )
    # then
    assert outcome.broken is True
    assert outcome.loop_errors == []  # the broken-state error names it instead


@pytest.mark.parametrize(
    ("close_error", "begin", "expected"),
    [
        (ProgrammingError("close failed"), True, "ProgrammingError('close failed')"),
        (LostConnection("gone"), False, "LostConnection('gone')"),
    ],
    ids=["breaks-nothing", "outside-a-transaction"],
)
async def test_the_loop_finalizer_s_close_that_breaks_nothing_reaches_the_loop_handler(
    execenv, close_error, begin, expected
):
    # when
    outcome = await stream_closed_by_the_loop_finalizer(
        execenv, close_error=close_error, begin=begin
    )
    # then
    assert outcome.broken is False
    assert outcome.loop_errors == [expected]  # "Task exception was never retrieved": not lost


async def test_the_pin_exit_forgets_a_cause_its_own_stream_close_recorded(execenv):
    # when
    error, broken_by = await pin_exit_whose_stream_close_loses_the_connection(execenv)
    # then
    assert type(error) is LostConnection
    assert broken_by is None

"""Positive controls for `refusal_of` and `state_after_two_turns` (tests/support/manager_models.py):
its detectors do report a coroutine dropped unclosed and a thread started, and a cancelled or
resolved future is not reported as pending, so an empty report or a `pending` state in the refusal
tests means something."""

import pytest

from tests.support.manager_models import (
    cancelled_one_call_soon_later,
    cancelled_right_away,
    leak_a_coroutine_and_refuse,
    refusal_of,
    resolved_future,
    start_a_thread_and_refuse,
    state_after_two_turns,
)


def test_refusal_of_reports_a_coroutine_dropped_unclosed():
    # when
    refusal = refusal_of(leak_a_coroutine_and_refuse, "_leaked_coroutine")
    # then
    assert refusal.message == "refused after leaking a coroutine"
    assert len(refusal.unawaited) == 1
    assert "_leaked_coroutine" in refusal.unawaited[0]


def test_refusal_of_ignores_unawaited_warnings_of_other_coroutines():
    # when
    refusal = refusal_of(leak_a_coroutine_and_refuse, "another_name")
    # then
    assert refusal.unawaited == []


def test_refusal_of_counts_a_started_thread():
    # when
    refusal = refusal_of(start_a_thread_and_refuse, "none")
    # then
    assert refusal.message == "refused after starting a thread"
    assert refusal.thread_starts == 1


@pytest.mark.parametrize("kind", ["future", "task"])
async def test_state_after_two_turns_reports_a_synchronously_cancelled_future_as_cancelled(kind):
    # given
    future = cancelled_right_away(kind)
    # when
    state = await state_after_two_turns(future)
    # then
    assert state == "cancelled"


async def test_state_after_two_turns_reports_a_task_cancelled_one_call_soon_later_as_cancelled():
    # given
    task = cancelled_one_call_soon_later()
    # when
    state = await state_after_two_turns(task)
    # then
    assert state == "cancelled"


async def test_state_after_two_turns_reports_a_resolved_future_as_done():
    # given
    future = resolved_future()
    # when
    state = await state_after_two_turns(future)
    # then
    assert state == "done"

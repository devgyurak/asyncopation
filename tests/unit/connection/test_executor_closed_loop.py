"""A pin left open in an event loop that is stopped and closed without finalizers (third review of
#22): the per-Context record of open pins keeps no row once the block's exit ran (even with no
running loop) or the executor was collected (the row holds it weakly)."""

from tests.support.executors.closed_loop import (
    opened_here,
    pin_left_open_in_a_closed_loop,
    registry_open,
)


async def test_a_pin_whose_exit_never_runs_leaves_no_row_once_its_executor_is_collected(execenv):
    # when: the pin's exit never runs (the loop is closed); nothing else holds the executor
    seen = pin_left_open_in_a_closed_loop("entered", keep_executor=False)
    # then: the weak reference in the row died with the executor, and took the row with it
    assert (seen.thread_exited, seen.error) == (True, None)
    assert (seen.rows_open, seen.rows_after) == (1, 0)


async def test_a_block_exit_without_a_running_loop_removes_its_row(execenv):
    # when: collecting the task runs the block's exit with no running loop; the executor is kept
    seen = pin_left_open_in_a_closed_loop("async_with", keep_executor=True)
    # then: the row went at the exit, not with the executor
    assert (seen.thread_exited, seen.error) == (True, None)
    assert (seen.rows_open, seen.rows_after) == (1, 0)


async def test_a_pin_raising_in_the_closed_loop_thread_fails_without_hanging(execenv):
    # given: the pool refuses every checkout
    execenv.default.borrow_error = ConnectionRefusedError("pool down")
    # when
    seen = pin_left_open_in_a_closed_loop("async_with", keep_executor=False, join_timeout=10.0)
    # then: the thread's loop was stopped and the thread ended, with pin()'s error as the outcome
    assert (seen.thread_exited, seen.error) == (True, "ConnectionRefusedError")
    assert (seen.rows_open, seen.rows_after) == (0, 0)


async def test_the_closed_loop_scenario_leaves_the_surrounding_registry_alone(execenv):
    # given: the surrounding test has opened `other` on its own loop
    await registry_open("other")
    # when
    pin_left_open_in_a_closed_loop("entered", keep_executor=False)
    # then: only the scenario's loop was forgotten
    assert opened_here("other") is True

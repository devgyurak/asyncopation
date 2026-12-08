"""`gather_or_stop_all` cancels and awaits the other children when one fails or time runs out;
`wait_while_running` surfaces how a worker ended and uses the poller it is given."""

import pytest

from tests.support.aio_cases import (
    GatherOutcome,
    gather_past_the_bound,
    gather_three_results,
    gather_with_one_failing,
    wait_for_a_worker,
    wait_with_a_recording_poller,
)


@pytest.mark.timeout(5)
async def test_a_failing_child_cancels_and_awaits_the_others():
    # when
    outcome = await gather_with_one_failing()
    # then
    assert outcome == GatherOutcome(error="ValueError", cancelled=2, done=3)


@pytest.mark.timeout(5)
async def test_running_past_the_bound_cancels_and_awaits_every_child():
    # the timeout cancels the gather, which cancels its children itself; `stop_all` then only
    # waits for them
    # when
    outcome = await gather_past_the_bound()
    # then
    assert outcome == GatherOutcome(error="TimeoutError", cancelled=3, done=3)


@pytest.mark.timeout(5)
async def test_children_that_all_finish_return_their_results_in_order():
    # when
    results = await gather_three_results()
    # then
    assert results == [1, 2, 3]


@pytest.mark.timeout(5)
@pytest.mark.parametrize(
    ("worker", "raised"),
    [
        pytest.param("sets", None, id="state-reached"),
        pytest.param("sets-then-returns", None, id="state-reached-then-worker-ended"),
        pytest.param("sets-while-asked", None, id="worker-ended-while-a-slow-predicate-answered"),
        pytest.param("fails", "RuntimeError", id="worker-failed-first"),
        pytest.param("returns", "AssertionError", id="worker-ended-first"),
    ],
)
async def test_waiting_while_a_worker_runs_surfaces_how_the_worker_ended(worker, raised):
    # when
    outcome = await wait_for_a_worker(worker)
    # then: never a bare timeout when the worker ended before the state was reached
    assert outcome == raised


@pytest.mark.timeout(5)
async def test_waiting_while_a_worker_runs_uses_the_given_poller():
    # when
    calls = await wait_with_a_recording_poller()
    # then
    assert calls == [1.5]

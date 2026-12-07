"""The helpers of `tests/support/executors/rollback_streams.py` themselves: the loop-finalizer
scenario keeps earlier leftovers out of its own handler and restores the loop's, and
`frame_locals_holding` finds every local on a traceback that refers to the raised error."""

import pytest

from tests.support.executors.rollback_streams import (
    frame_locals_holding_case,
    loop_finalizer_after_an_unretrieved_task_error,
)


async def test_the_loop_finalizer_scenario_hands_earlier_leftovers_to_the_handler_before_it(
    execenv,
):
    # when
    probe = await loop_finalizer_after_an_unretrieved_task_error(execenv)
    # then
    assert probe.loop_errors == []
    assert probe.earlier_handler == ["RuntimeError('left by an earlier test')"]


async def test_the_loop_finalizer_scenario_restores_the_loop_s_exception_handler(execenv):
    # when
    probe = await loop_finalizer_after_an_unretrieved_task_error(execenv)
    # then
    assert probe.handler_restored is True


@pytest.mark.parametrize(
    ("case", "held"),
    [
        pytest.param("holding", ["_raise_holding.held", "_raise_holding.error"], id="holding"),
        pytest.param("deeper", ["_raise_holding.held", "_raise_holding.error"], id="deeper"),
        pytest.param("clean", [], id="clean"),
        pytest.param("raised-again", ["_hold_and_raise_again.kept"], id="raised-again"),
        pytest.param("kept-by-the-catcher", ["_caught_and_kept.kept"], id="kept-by-the-catcher"),
        pytest.param("in-a-list", ["_raise_from_a_list.errors"], id="in-a-list"),
        pytest.param("in-a-tuple", ["_raise_from_a_tuple.errors"], id="in-a-tuple"),
        pytest.param("other-errors-in-a-list", [], id="other-errors-in-a-list"),
    ],
)
def test_frame_locals_holding_names_every_local_that_refers_to_the_error(case, held):
    # when
    found = frame_locals_holding_case(case)
    # then
    assert sorted(found) == sorted(held)

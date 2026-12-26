"""A cancel at every step of the loop, in every kind of call of the Oracle driver (ADR-0024 Decision 7)."""

import pytest

from tests.support.oracle_fakes import (
    CALLS,
    Swept,
    cancelled_at_every_step,
    left_open_by_a_cancelled_close,
    left_open_by_a_cancelled_open,
)

CALL = pytest.mark.parametrize("call", list(CALLS))
TIMES = pytest.mark.parametrize("times", [1, 2, 3], ids=["once", "twice", "three times"])
ANSWERS = pytest.mark.parametrize("answers", [True, False], ids=["answered", "not answered"])


@CALL
@TIMES
@ANSWERS
async def test_a_cancel_leaves_no_transaction_no_call_and_no_turn_behind(call, times, answers):
    # when
    swept = await cancelled_at_every_step(call, times, answers)
    # then
    assert swept == Swept(swept.steps, swept.cost_the_connection)
    assert swept.steps > 5


@TIMES
async def test_a_cancel_while_a_connection_is_opened_gives_the_turn_back(times):
    # when
    swept = await cancelled_at_every_step("fetch_all", times, True, empty_pool=True)
    # then
    assert swept == Swept(swept.steps, swept.cost_the_connection)
    assert swept.steps > 8


@TIMES
async def test_a_cancel_during_the_health_check_leaves_nothing(times):
    # when
    swept = await cancelled_at_every_step("fetch_all", times, True, health_checks=True)
    # then
    assert swept == Swept(swept.steps, swept.cost_the_connection)
    assert swept.steps > 8


@pytest.mark.parametrize("call", ["fetch_all", "execute", "execute_many", "stream"])
async def test_an_answered_cancel_outside_a_transaction_never_costs_the_connection(call):
    # when
    swept = await cancelled_at_every_step(call, 1, True)
    # then
    assert swept.cost_the_connection == 0


@pytest.mark.parametrize(
    "sweep",
    [
        pytest.param(left_open_by_a_cancelled_open, id="open"),
        pytest.param(left_open_by_a_cancelled_close, id="close"),
    ],
)
async def test_a_cancel_of_open_or_close_leaves_no_connection_open(sweep):
    # when
    steps, left = await sweep()
    # then
    assert (steps > 8, left) == (True, [])

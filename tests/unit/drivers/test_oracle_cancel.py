"""A cancel at every step of the loop, in every kind of call of the Oracle driver (ADR-0024 Decision 7)."""

import pytest

from tests.support.oracle_fakes import CALLS, Swept, cancelled_at_every_step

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
    assert swept == Swept(steps=swept.steps)
    assert swept.steps > 5


@TIMES
async def test_a_cancel_while_a_connection_is_opened_gives_the_turn_back(times):
    # when
    swept = await cancelled_at_every_step("fetch_all", times, True, empty_pool=True)
    # then
    assert swept == Swept(steps=swept.steps)
    assert swept.steps > 8

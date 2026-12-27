"""``rolled_back()`` (ADR-0025) over fake drivers: entering, leaving, and what it refuses because it could not roll it
back."""

import asyncio

import pytest

from tests.support.executors.fakes import DEFAULT_ROWS
from tests.support.rollback.entering import (
    close_and_go_on,
    close_refuses_while_it_waits,
    close_while_entering,
    failing_test_with_a_loss,
    in_three_tasks,
    leaving_is_cancelled,
    pool_after,
    pool_of_another_alias,
    query_after_the_loop_was_closed,
    refused,
    two_aliases_of_which_one_fails,
)


async def test_it_may_be_entered_used_and_left_in_different_tasks(execenv):
    # when
    kinds = await in_three_tasks(execenv)
    # then
    assert kinds == ["begin", "savepoint", "fetch_all", "rollback_to_savepoint", "rollback"]


@pytest.mark.parametrize("open_before", [True, False])
async def test_it_closes_the_pool_that_it_opened_and_no_other(execenv, open_before):
    # when
    open_after = await pool_after(execenv, open_before=open_before)
    # then
    assert open_after is open_before


@pytest.mark.parametrize(
    ("what", "message"),
    [
        ("nested", "already open for 'default'"),
        ("entered twice", "call rolled_back() again"),
        ("in a block", "is under way"),
        ("a statement is under way", "is under way"),
        ("another alias", "rolled_back(..., 'other')"),
        ("another loop", "in another event loop"),
        ("setup() in another loop", "in another event loop"),
    ],
)
async def test_what_it_could_not_roll_back_raises(execenv, what, message):
    # when
    error, still_rolled_back = await refused(what)
    # then
    assert type(error) is RuntimeError
    assert message in str(error)
    assert not still_rolled_back


async def test_the_pool_of_another_alias_may_be_opened_and_closed(execenv):
    # when
    opened, open_after_close = await pool_of_another_alias(execenv)
    # then
    assert opened
    assert not open_after_close


async def test_several_aliases_are_all_entered_or_none(execenv):
    # when
    error, left = await two_aliases_of_which_one_fails(execenv)
    # then: the first one was rolled back, and no pool is open
    assert isinstance(error, ValueError)
    assert left == ["begin", "savepoint", "rollback_to_savepoint", "rollback"]


async def test_close_keeps_the_transaction_for_what_the_test_does_next(execenv):
    # when
    sent = await close_and_go_on(execenv)
    # then
    assert sent == [
        "begin",
        "asyncopation_t0",
        "before",
        "after close",
        "after setup",
        "asyncopation_t0",
        "rollback",
    ]


async def test_close_refuses_new_queries_while_it_waits_as_in_production(execenv):
    # when
    error, still_open = await close_refuses_while_it_waits(execenv)
    # then
    assert isinstance(error, RuntimeError)
    assert "closing" in str(error)
    assert still_open


async def test_entering_fails_when_the_pool_is_closed_meanwhile(execenv):
    # when
    error, still_rolled_back = await close_while_entering(execenv)
    # then
    assert isinstance(error, RuntimeError)
    assert "while rolled_back() was being entered" in str(error)
    assert not still_rolled_back


async def test_a_cancel_while_leaving_does_not_stop_the_rollback(execenv):
    # when
    error, last, still_rolled_back = await leaving_is_cancelled(execenv)
    # then
    assert isinstance(error, asyncio.CancelledError)
    assert last == "rollback"
    assert not still_rolled_back


async def test_the_error_of_the_test_wins_over_the_loss_of_its_transaction(execenv):
    # when
    error = await failing_test_with_a_loss(execenv)
    # then
    assert isinstance(error, AssertionError)
    assert "may have stayed" in "".join(error.__notes__)


async def test_a_loop_that_was_closed_does_not_count(execenv):
    # when
    rows, still_rolled_back = await query_after_the_loop_was_closed()
    # then
    assert rows == list(DEFAULT_ROWS)
    assert not still_rolled_back

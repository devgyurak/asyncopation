"""``rolled_back()`` (ADR-0025) over fake drivers: entering, leaving, and what it refuses because it could not roll it
back."""

import asyncio

import pytest

from asyncopation.errors import ConcurrentQueryError
from tests.support.executors.fakes import DEFAULT_ROWS
from tests.support.rollback.entering import (
    after_a_block_that_nobody_left,
    begun_in_another_thread_at_the_last_moment,
    block_in_a_generator_that_nobody_finishes,
    block_that_close_did_not_wait_for,
    block_that_gets_its_turn_while_close_goes_on,
    cancelled_when_the_pool_was_just_open,
    close_and_go_on,
    close_refuses_while_it_waits,
    close_that_has_begun_while_entering,
    close_that_runs_out_of_time,
    close_that_waits_for_the_test,
    close_while_entering,
    counted_after_another_thread_entered,
    enter_beside_a_statement_that_is_rolled_back,
    entered_in_another_loop_meanwhile,
    failing_setup_of_another_alias,
    failing_test_with_a_loss,
    failure_while_leaving_one_of_two,
    garbage_of_a_failed_statement,
    garbage_of_a_loss,
    half_read_stream,
    in_three_tasks,
    late_end,
    leaving_is_cancelled,
    leaving_is_cancelled_after_a_loss,
    left_inside_a_block,
    limits,
    name_of_type,
    pool_after,
    pool_of_another_alias,
    query_after_the_loop_was_closed,
    refused,
    refused_while_it_was_opening,
    setup_that_fails_after_the_test_began,
    statement_that_starts_meanwhile,
    task_in_a_block_that_was_left,
    two_aliases_of_which_one_fails,
    two_tasks_enter_at_once,
    two_tasks_enter_side_by_side,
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
        ("a block on another alias", "on 'other' is under way"),
        ("a statement in another loop", "on 'default' is under way"),
        ("another alias", "rolled_back(..., 'other')"),
        ("another loop", "in another event loop"),
        ("another loop with a pool", "in another event loop"),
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


@pytest.mark.parametrize("opened_by", ["query", "setup()"])
async def test_a_query_that_waited_for_the_pool_of_another_alias_raises(execenv, opened_by):
    # when: the pool was opening when the test began
    error, sent, open_after = await refused_while_it_was_opening(execenv, opened_by)
    # then
    assert type(error) is RuntimeError
    assert "rolled_back(..., 'other')" in str(error)
    assert sent == []
    assert not open_after


async def test_a_statement_that_starts_while_it_is_entered_raises(execenv):
    # when
    error = await statement_that_starts_meanwhile(execenv)
    # then
    assert type(error) is RuntimeError
    assert "is under way" in str(error)


async def test_a_statement_that_another_thread_was_about_to_start_raises(execenv):
    # when
    error, counted = await counted_after_another_thread_entered("other")
    # then
    assert type(error) is RuntimeError
    assert "in another thread" in str(error)
    assert counted == 0


async def test_a_statement_that_another_thread_starts_at_the_last_moment_is_noticed(
    execenv, monkeypatch
):
    # when
    error, still_rolled_back = await begun_in_another_thread_at_the_last_moment(monkeypatch)
    # then
    assert type(error) is RuntimeError
    assert "on 'other' is under way" in str(error)
    assert not still_rolled_back


async def test_of_two_event_loops_that_enter_at_once_one_raises(execenv, monkeypatch):
    # when
    error, open_for = await entered_in_another_loop_meanwhile(monkeypatch)
    # then
    assert type(error) is RuntimeError
    assert "in another event loop" in str(error)
    assert open_for == 1


async def test_a_statement_that_is_rolled_back_does_not_keep_others_from_entering(execenv):
    # when
    found = await enter_beside_a_statement_that_is_rolled_back(execenv)
    # then
    assert found == ["default", "other"]


async def test_entering_fails_when_close_has_begun(execenv):
    # when
    error = await close_that_has_begun_while_entering(execenv)
    # then
    assert type(error) is RuntimeError
    assert "while rolled_back() was being entered" in str(error)


async def test_a_setup_that_fails_later_leaves_the_transaction_alone(execenv):
    # when
    error, connections, open_after = await setup_that_fails_after_the_test_began(execenv)
    # then: the query after it did not open the pool again
    assert isinstance(error, ValueError)
    assert connections == 1
    # and what setup() could not close is closed with the test
    assert not open_after


async def test_a_failure_while_leaving_one_alias_does_not_keep_the_others(execenv, monkeypatch):
    # when
    error, still_rolled_back = await failure_while_leaving_one_of_two(monkeypatch)
    # then
    assert isinstance(error, ValueError)
    assert not still_rolled_back


async def test_the_limit_reaches_the_driver(execenv):
    # when
    found = await limits()
    # then
    assert found == [5.0, None, 7]


async def test_a_stream_that_was_not_read_to_its_end_holds_nothing_up(execenv):
    # when
    error, next_test, closing = await half_read_stream(execenv)
    # then
    assert isinstance(error, AssertionError)
    assert next_test == DEFAULT_ROWS
    assert closing < 2


@pytest.mark.parametrize("what", ["statement", "unit of a pin"])
async def test_what_was_in_flight_in_a_test_does_not_count_after_it(execenv, what):
    # when
    in_flight = await late_end(what)
    # then: only the one that began after the test
    assert in_flight == 1


async def test_a_close_does_not_wait_for_what_a_test_left(execenv):
    # when
    went_on = await close_that_waits_for_the_test(execenv)
    # then
    assert went_on


async def test_a_failing_setup_leaves_the_transaction_alone(execenv):
    # when
    error, sent = await failing_setup_of_another_alias(execenv)
    # then
    assert isinstance(error, ValueError)
    assert sent == ["before", "after"]


async def test_the_faster_of_two_tasks_enters_and_closes_the_pool_of_the_other(execenv):
    # when
    errors, open_after = await two_tasks_enter_at_once(execenv)
    # then
    assert list(map(name_of_type, errors)) == ["RuntimeError", "NoneType"]
    assert not open_after


async def test_of_two_tasks_that_enter_side_by_side_one_raises(execenv):
    # when
    found = await two_tasks_enter_side_by_side()
    # then: and it stands in front of the pool, not of the other one
    assert found == ["NoneType", "RuntimeError", "GatedDriver"]


@pytest.mark.parametrize("same_task", [True, False])
async def test_a_block_that_a_test_abandoned_does_not_reach_the_next_one(execenv, same_task):
    # when
    after = await block_in_a_generator_that_nobody_finishes(execenv, same_task=same_task)
    # then: the test that left it is told
    assert type(after.leaving) is RuntimeError
    assert not after.guarded
    # and the next one is not disturbed
    of_a_query, of_a_block = after.of_the_generator
    assert type(of_a_query) is type(of_a_block) is ConcurrentQueryError
    assert "the test that opened this async_atomic block has ended" in str(of_a_query)
    assert str(of_a_block) == str(of_a_query)
    assert after.sent == ["outside a block", "first", "second"]
    assert after.still_in_its_block


@pytest.mark.parametrize("in_a_generator", [False, True])
@pytest.mark.parametrize(("left_elsewhere", "expected"), [(False, DEFAULT_ROWS), (True, None)])
async def test_a_block_that_nobody_left_does_not_stop_the_queries_after_it(
    execenv, in_a_generator, left_elsewhere, expected
):
    # when
    after, in_the_next = await after_a_block_that_nobody_left(
        in_a_generator=in_a_generator, left_elsewhere=left_elsewhere
    )
    # then
    assert after == expected
    assert in_the_next == DEFAULT_ROWS


@pytest.mark.parametrize(
    "how",
    [
        pytest.param({}, id="block"),
        pytest.param({"in_a_generator": True}, id="generator"),
        pytest.param({"context_is_lost": True}, id="lost-context"),
        pytest.param({"context_is_lost": True, "an_older_block_is_back": True}, id="older-context"),
        pytest.param(
            {"in_a_generator": True, "context_is_lost": True}, id="generator-lost-context"
        ),
    ],
)
async def test_nothing_in_a_block_commits_when_the_test_was_left_inside_it(execenv, how):
    # when
    after = await left_inside_a_block(execenv, **how)
    # then
    assert after.sent == []
    assert set(map(type, after.errors)) == {ConcurrentQueryError}
    (message,) = set(map(str, after.errors))
    assert "the test that opened this async_atomic block has ended" in message
    # and the task goes on after the block
    assert after.later == DEFAULT_ROWS


@pytest.mark.parametrize("after", ["signal", "query", "block"])
async def test_a_task_in_a_block_that_was_left_is_refused_once_the_block_is_found_again(
    execenv, after
):
    # when
    error = await task_in_a_block_that_was_left(execenv, after=after)
    # then
    assert isinstance(error, ConcurrentQueryError)


@pytest.mark.parametrize("later", [False, True])
async def test_a_cancel_when_the_pool_was_just_open_does_not_leave_it_open(execenv, later):
    # when
    error, is_open = await cancelled_when_the_pool_was_just_open(execenv, later=later)
    # then: nobody could close it any more
    assert isinstance(error, asyncio.CancelledError)
    assert not is_open


async def test_a_failed_statement_keeps_nothing_alive(execenv):
    # when
    gone = await garbage_of_a_failed_statement(execenv)
    # then
    assert gone


async def test_an_error_while_leaving_keeps_nothing_alive(execenv):
    # when
    gone = await garbage_of_a_loss(execenv)
    # then
    assert gone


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


async def test_a_block_goes_on_after_a_close_that_did_not_wait_for_it(execenv):
    # when
    error, later = await block_that_close_did_not_wait_for(execenv)
    # then: its pool stays open
    assert isinstance(error, TimeoutError)
    assert later is None


async def test_a_block_begins_while_a_close_that_did_not_wait_for_it_goes_on(execenv):
    # when
    error, of_close = await block_that_gets_its_turn_while_close_goes_on(execenv)
    # then
    assert error is None
    assert isinstance(of_close, TimeoutError)


async def test_a_close_that_runs_out_of_time_says_what_stays_open(execenv):
    # when
    error, still_open = await close_that_runs_out_of_time(execenv)
    # then
    assert isinstance(error, TimeoutError)
    assert str(error).endswith("drivers were closed but for those that rolled_back() holds")
    assert still_open == ["default"]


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


async def test_a_cancel_while_leaving_does_not_hide_a_loss(execenv):
    # when
    error = await leaving_is_cancelled_after_a_loss(execenv)
    # then
    assert isinstance(error, asyncio.CancelledError)
    assert "may have stayed" in "".join(error.__notes__)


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

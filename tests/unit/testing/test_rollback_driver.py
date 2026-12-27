"""The driver behind ``rolled_back()`` (ADR-0025): which savepoints stand for what a borrower does, how the loss of the
transaction shows, and who waits for the one connection. ``t<n>`` are its savepoints, ``t`` the one it keeps newest on
MySQL and MariaDB."""

import asyncio
from types import NoneType

import pytest
from django.db import InterfaceError

from asyncopation.connection.engines import FACTORIES
from asyncopation.drivers.base import PoolStats
from asyncopation.testing import rollback_driver
from asyncopation.testing.rollback_driver import TRAITS, TransactionLost
from tests.support.executors.fakes import LostConnection
from tests.support.rollback.unit import (
    another_statement_after_the_cancel,
    block_that_waits_for_another_task,
    cancelled_waiters,
    cancelled_while_the_test_ends,
    capabilities_in_front_of,
    commit_with_a_violated_constraint,
    connection_lost_at_the_end,
    discarded_by_a_borrower,
    end_of_a_stream_whose_connection_was_given_back,
    errors_that_win_over_a_loss,
    failed_start,
    interceptor_that_queries_at_the_end,
    leave_during_a_statement,
    leave_in_the_task_that_holds_it,
    leave_when_it_is_given_back_at_the_limit,
    leave_when_the_holder_ends_meanwhile,
    leave_with_a_borrower,
    log_of,
    log_of_the_frame,
    long_queue,
    lose,
    not_returned,
    notes_of,
    order_of_waiters,
    passed_through,
    rollback_that_fails_at_the_end,
    second_borrow_inside_a_block,
    second_borrow_of_the_holder,
    second_cancel_while_starting,
    stalled_server_at_the_end,
    statement_beside_a_pause,
    statement_that_ends_late,
    statement_that_never_ends,
    stream_inside_a_block,
    stream_outside_a_block,
    unknown_start_at_the_end,
    use_after_the_end,
)

NOT_RETURNED = "returning the connection also raised ValueError('not taken back')"


@pytest.mark.parametrize(
    ("vendor", "expected"),
    [
        ("postgresql", ["begin", "save t0", "immediate", "undo t0", "rollback"]),
        ("mysql", ["begin", "save t0", "save t", "undo t0", "rollback"]),
        ("oracle", ["begin", "save t0", "immediate", "undo t0", "rollback"]),
    ],
)
async def test_the_test_runs_between_a_savepoint_and_a_rollback(vendor, expected):
    # when
    sent = await log_of_the_frame(vendor)
    # then
    assert sent == expected


@pytest.mark.parametrize(
    ("vendor", "step", "expected"),
    [
        ("postgresql", "statement", ["save t1", "stmt", "release t1"]),
        ("postgresql", "failing statement", ["save t1", "stmt", "undo t1", "release t1"]),
        ("postgresql", "failing array", ["save t1", "stmt", "undo t1", "release t1"]),
        ("oracle", "statement", ["stmt"]),
        ("oracle", "failing statement", ["stmt"]),
        ("oracle", "failing array", ["save t1", "stmt", "undo t1", "release t1"]),
        ("mysql", "statement", ["stmt"]),
        ("mysql", "failing statement", ["stmt", "release t", "save t"]),
        ("mysql", "failing array", ["stmt", "release t", "save t"]),
    ],
)
async def test_a_statement_outside_a_block_has_a_savepoint_where_its_failure_would_spoil_the_test(
    vendor, step, expected
):
    # when
    sent = await log_of(vendor, step)
    # then
    assert sent == expected


@pytest.mark.parametrize(
    ("vendor", "step", "expected"),
    [
        ("postgresql", "commit", ["save t1", "deferred", "stmt", "immediate", "release t1"]),
        (
            "postgresql",
            "rollback",
            ["save t1", "deferred", "stmt", "undo t1", "release t1", "immediate"],
        ),
        ("mysql", "commit", ["save t1", "save t", "stmt", "release t1", "save t"]),
        (
            "mysql",
            "rollback",
            ["save t1", "save t", "stmt", "undo t1", "save t", "release t1", "save t"],
        ),
        ("oracle", "left open", ["save t1", "deferred", "undo t1", "release t1", "immediate"]),
        (
            "postgresql",
            "failure in a block",
            ["save t1", "deferred", "stmt", "undo t1", "release t1", "immediate"],
        ),
        (
            "mysql",
            "nested",
            [
                "save t1",
                "save t",
                "save s_x1",
                "save t",
                "release s_x1",
                "save t",
                "release t1",
                "save t",
            ],
        ),
        ("postgresql", "no block", []),
    ],
)
async def test_a_block_is_a_savepoint_and_has_its_constraints_checked_at_the_end(
    vendor, step, expected
):
    # when
    sent = await log_of(vendor, step)
    # then
    assert sent == expected


async def test_a_violated_constraint_undoes_the_block_and_raises_like_a_failed_commit():
    # when
    error, sent = await commit_with_a_violated_constraint("postgresql")
    # then
    assert isinstance(error, ValueError)
    assert sent == [
        "save t1",
        "deferred",
        "immediate",
        "undo t1",
        "release t1",
        "immediate",
    ]


@pytest.mark.parametrize(
    ("how", "first", "rows_may_stay"),
    [
        ("cancelled", asyncio.CancelledError, False),
        ("disconnected", LostConnection, False),
        ("end of a block", TransactionLost, True),
        ("asked after a failure", ValueError, True),
        ("lost at the end of a block", TransactionLost, False),
        ("lost after a failure", ValueError, False),
        ("cancelled BEGIN", asyncio.CancelledError, False),
        ("cancelled COMMIT", asyncio.CancelledError, False),
        ("cancelled ROLLBACK", asyncio.CancelledError, False),
        ("cancelled while it asks", asyncio.CancelledError, False),
        ("cancelled behind a savepoint", asyncio.CancelledError, False),
    ],
)
async def test_after_the_loss_of_the_transaction_every_call_raises(how, first, rows_may_stay):
    # when
    loss = await lose(how)
    # then: nothing is sent any more, and the first error is named as the reason
    assert isinstance(loss.first, first)
    assert "this ended the transaction" in "".join(notes_of(loss.first))
    assert isinstance(loss.later, TransactionLost)
    assert loss.later.__cause__ is not None
    assert loss.sent_later == []
    # an open block counts as broken, so its hooks do not run
    assert loss.is_disconnect
    # leaving tells it too
    assert isinstance(loss.problem, TransactionLost)
    assert ("may have stayed" in str(loss.problem)) is rows_may_stay


async def test_a_loss_that_nothing_noticed_is_told_when_the_test_ends():
    # when
    problem = await unknown_start_at_the_end()
    # then
    assert isinstance(problem, TransactionLost)
    assert "may have stayed" in str(problem)


async def test_borrowers_get_the_connection_in_the_order_of_asking():
    # when
    order = await order_of_waiters()
    # then
    assert order == [0, 1, 2, 3, 4]


async def test_a_queue_that_moves_may_take_longer_than_the_limit():
    # when: 8 times 0.05 s, with a limit of 0.2 s
    errors = await long_queue(borrowers=8, each=0.05, limit=0.2)
    # then
    assert errors == [None] * 8


async def test_a_queue_that_does_not_move_raises_and_names_the_holder():
    # when
    error, holder = await block_that_waits_for_another_task()
    # then
    assert type(error) is RuntimeError
    assert repr(holder) in str(error)
    assert "inside an async_atomic block" in str(error)


async def test_the_holder_may_borrow_again_outside_a_block():
    # when: as an interceptor does that runs a query of its own
    sent = await second_borrow_of_the_holder()
    # then: another task waited
    assert sent == ["inner"]


async def test_a_second_borrow_inside_a_block_raises_instead_of_joining_it():
    # when
    error = await second_borrow_inside_a_block()
    # then
    assert type(error) is RuntimeError
    assert "inside an async_atomic block" in str(error)


async def test_a_stream_inside_a_block_keeps_the_connection():
    # when
    sent = await stream_inside_a_block()
    # then: the other task has not got it
    assert sent == ["save t1", "save t", "rows", "stmt"]


async def test_the_end_of_a_stream_does_not_take_the_connection_from_another_task():
    # when
    error, sent = await end_of_a_stream_whose_connection_was_given_back()
    # then: the third one waited for the block
    assert isinstance(error, InterfaceError)
    assert sent == ["rows", "in the block", "third"]


async def test_a_rollback_that_fails_at_the_end_returns_the_connection():
    # when: returning it rolls back too, or drops it
    problem, released = await rollback_that_fails_at_the_end()
    # then
    assert problem is None
    assert released == [True]


async def test_what_is_known_of_the_server_and_the_pool_is_passed_on():
    # when
    server_data, stats = await passed_through()
    # then
    assert server_data == "what the server said"
    assert stats == PoolStats(3, 2, 1)


async def test_a_cancelled_waiter_loses_neither_the_turn_nor_the_transaction():
    # when
    sent, problem = await cancelled_waiters()
    # then
    assert sent == ["third"]
    assert problem is None


async def test_the_body_of_a_stream_outside_a_block_may_run_queries():
    # when
    chunks, sent = await stream_outside_a_block()
    # then
    assert chunks == [[(1,), (2,)], [(3,)]]
    assert sent == ["rows", "body", "body"]


async def test_a_connection_that_was_given_back_cannot_be_used():
    # when
    errors = await use_after_the_end()
    # then
    assert list(map(type, errors)) == [InterfaceError] * 3


async def test_leaving_waits_for_a_borrower_and_names_it():
    # when: it ends within the limit
    left = await leave_with_a_borrower(ends=True)
    # then
    assert left.borrower is None
    assert "the borrower" in str(left.problem)
    # who waited is refused, and who comes later
    assert "ended while this query waited" in str(left.waiter)
    assert "was ending" in str(left.late)
    assert left.released == [True]


async def test_leaving_cancels_a_borrower_that_does_not_end():
    # when
    left = await leave_with_a_borrower(ends=False)
    # then
    assert isinstance(left.borrower, asyncio.CancelledError)
    assert "the borrower" in str(left.problem)
    assert left.released == [True]
    assert left.ended_first


async def test_leaving_does_not_wait_for_ever_when_borrowers_may(monkeypatch):
    # given
    monkeypatch.setattr(rollback_driver, "DEFAULT_TIMEOUT", 0.05)
    # when
    left = await leave_with_a_borrower(ends=False, limit=None)
    # then
    assert isinstance(left.borrower, asyncio.CancelledError)
    assert left.released == [True]


async def test_leaving_names_the_task_whose_statement_it_cancelled():
    # when
    problem = await leave_during_a_statement()
    # then
    assert isinstance(problem, TransactionLost)
    assert "'left running'" in str(problem)


async def test_leaving_in_the_task_that_holds_the_connection_does_not_wait_for_it():
    # when
    problem, took = await leave_in_the_task_that_holds_it()
    # then
    assert isinstance(problem, RuntimeError)
    assert took < 2


@pytest.mark.parametrize("kind", ["begin", "savepoint"])
async def test_a_failed_start_returns_the_connection(kind):
    # when
    error, released = await failed_start(kind)
    # then
    assert isinstance(error, ValueError)
    assert released == [True]


async def test_the_error_of_the_caller_wins_over_a_loss_while_cleaning_up():
    # when
    errors, reasons = await errors_that_win_over_a_loss()
    # then: leaving names it as the reason, where the driver knew it
    assert list(map(str, errors)) == ["refused", "body", "violated"]
    assert list(map(str, reasons)) == ["refused", "no such savepoint", "violated"]


async def test_a_pause_waits_for_the_statement_and_holds_the_next_one_back():
    # when
    waited, paused, resumed = await statement_beside_a_pause()
    # then: the statement and what this driver adds to it are one unit
    assert waited
    assert paused == ["save t1", "slow", "release t1"]
    assert resumed == [*paused, "save t2", "next", "release t2"]


@pytest.mark.parametrize(
    "call", [("begin",), ("commit",), ("rollback",), ("savepoint", "s"), ("release_savepoint", "s")]
)
async def test_a_cancel_while_the_test_ends_is_raised_after_the_call(call):
    # when
    error, problem = await cancelled_while_the_test_ends(*call)
    # then: the transaction is not lost
    assert isinstance(error, asyncio.CancelledError)
    assert problem is None


async def test_a_second_cancel_while_starting_still_returns_the_connection():
    # when
    error, returned = await second_cancel_while_starting()
    # then
    assert isinstance(error, asyncio.CancelledError)
    assert returned == ["to its end"]


async def test_a_server_that_answers_no_rollback_does_not_stop_the_runner(monkeypatch):
    # when
    problem, released = await stalled_server_at_the_end(monkeypatch)
    # then
    assert isinstance(problem, TransactionLost)
    assert released == [True]


@pytest.mark.parametrize(
    ("kind", "problem"),
    [("rollback_to_savepoint", TransactionLost), ("savepoint", NoneType), ("rollback", NoneType)],
)
async def test_a_connection_that_is_lost_at_the_end_is_returned(kind, problem):
    # when
    found, released = await connection_lost_at_the_end(kind)
    # then
    assert isinstance(found, problem)
    assert released == [True]


async def test_nothing_is_sent_while_a_cancelled_statement_ends(monkeypatch):
    # when: it takes longer than the limit of the test
    problem, sent = await statement_that_ends_late()
    # then
    assert isinstance(problem, TransactionLost)
    assert sent == []


async def test_a_statement_that_never_ends_has_its_connection_for_itself(monkeypatch):
    # when
    problem, sent, discarded = await statement_that_never_ends(monkeypatch)
    # then: not even a rollback is sent, by the pool neither, and nobody else gets the connection
    assert isinstance(problem, TransactionLost)
    assert "did not end" in str(problem.__cause__)
    assert sent == []
    assert discarded == 1


async def test_a_borrower_that_discards_the_connection_loses_the_transaction():
    # when
    discarded, later, problem = await discarded_by_a_borrower()
    # then
    assert discarded == 1
    assert isinstance(later, TransactionLost)
    assert isinstance(problem, TransactionLost)


@pytest.mark.parametrize(
    ("lost", "left", "expected", "message", "notes"),
    [
        (True, False, TransactionLost, "may have stayed", [NOT_RETURNED]),
        (False, True, RuntimeError, "the waiter", [NOT_RETURNED]),
        (False, False, ValueError, "not taken back", []),
    ],
)
async def test_a_connection_that_is_not_taken_back_is_told_beside_the_problem(
    lost, left, expected, message, notes
):
    # when
    problem = await not_returned(lost=lost, left=left)
    # then
    assert type(problem) is expected
    assert message in str(problem)
    assert getattr(problem, "__notes__", []) == notes


@pytest.mark.parametrize(
    "leave", [leave_when_the_holder_ends_meanwhile, leave_when_it_is_given_back_at_the_limit]
)
async def test_a_connection_that_becomes_free_at_the_last_moment_is_no_loss(leave):
    # when
    problem = await leave()
    # then
    assert type(problem) is RuntimeError
    assert "the holder" in str(problem)


async def test_a_borrower_that_catches_the_cancel_sends_nothing_more():
    # when
    error, sent = await another_statement_after_the_cancel()
    # then
    assert type(error).__name__ == "InterfaceError"
    assert "another" not in sent


async def test_a_second_query_of_a_borrower_is_refused_when_leaving_has_begun():
    # when
    error = await interceptor_that_queries_at_the_end()
    # then
    assert type(error) is RuntimeError
    assert "while rolled_back() was ending" in str(error)


def test_every_supported_engine_has_its_traits():
    # when
    engines = set(TRAITS)
    # then
    assert engines == set(FACTORIES)


async def test_the_capabilities_know_no_stream_that_stays_open():
    # when: with either of the two, leaving a block with an open stream could close the connection of the test
    capabilities = await capabilities_in_front_of(
        server_side_cursors=True, rollback_discards_open_streams=True
    )
    # then
    assert not capabilities.server_side_cursors
    assert not capabilities.rollback_discards_open_streams


async def test_leaving_takes_the_connection_from_a_borrower_that_ignores_the_cancel(monkeypatch):
    # given
    monkeypatch.setattr(rollback_driver, "ROLLBACK_LIMIT", 0.05)
    # when
    left = await leave_with_a_borrower(ends=False, stubborn=True)
    # then: what it does later cannot reach the connection
    assert "the borrower" in str(left.problem)
    assert left.released == [True]
    assert not left.ended_first
    assert isinstance(left.kept, InterfaceError)
    assert "returned to rolled_back()" in str(left.kept)

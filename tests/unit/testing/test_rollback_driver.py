"""The driver behind ``rolled_back()`` (ADR-0025): which savepoints stand for what a borrower does, how the loss of the
transaction shows, and who waits for the one connection. ``t<n>`` are its savepoints, ``t`` the one it keeps newest on
MySQL and MariaDB."""

import asyncio

import pytest
from django.db import InterfaceError

from asyncopation.testing.rollback_driver import TransactionLost
from tests.support.executors.fakes import LostConnection
from tests.support.rollback.unit import (
    block_that_waits_for_another_task,
    cancelled_waiters,
    commit_with_a_violated_constraint,
    leave_with_a_borrower,
    log_of,
    log_of_the_frame,
    long_queue,
    lose,
    order_of_waiters,
    second_borrow_of_the_holder,
    stream_outside_a_block,
    unknown_start_at_the_end,
    use_after_the_end,
)


@pytest.mark.parametrize(
    ("vendor", "expected"),
    [
        ("postgresql", ["begin", "save t0", "immediate", "undo t0", "rollback"]),
        ("mysql", ["begin", "save t0", "save t", "undo t0", "save t", "rollback"]),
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
    ],
)
async def test_after_the_loss_of_the_transaction_every_call_raises(how, first, rows_may_stay):
    # when
    loss = await lose(how)
    # then: nothing is sent any more, and the first error is named as the reason
    assert isinstance(loss.first, first)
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


async def test_leaving_takes_the_connection_from_a_borrower_that_ignores_the_cancel():
    # when
    left = await leave_with_a_borrower(ends=False, stubborn=True)
    # then
    assert "the borrower" in str(left.problem)
    assert left.released == [True]

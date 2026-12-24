"""Borrows of `MySQLDriver` get a connection in the order they asked for it (#115, ADR-0001 Decision 8)."""

import pytest
from django.db import OperationalError

from asyncopation.drivers.base import PoolStats
from tests.support.mysql_pool_order import (
    borrow_after_one_that_failed,
    borrows_at_the_same_time,
    borrows_that_overtook_a_waiting_one,
    close_while_borrows_wait,
    open_driver,
    order_served,
    order_served_after_a_timeout,
    order_served_without_a_cancelled_one,
)


async def test_a_later_borrow_does_not_overtake_a_waiting_one():
    # when
    overtaken = await borrows_that_overtook_a_waiting_one(await open_driver())
    # then
    assert overtaken == 0


async def test_waiting_borrows_are_served_in_the_order_they_came():
    # when
    served = await order_served(await open_driver())
    # then
    assert served == [0, 1, 2, 3, 4]


async def test_every_connection_of_the_pool_can_be_borrowed():
    # given: one of them was there from the start, the other one is above min_size
    driver = await open_driver(size=2)
    # when
    borrowed = await borrows_at_the_same_time(driver)
    # then
    assert borrowed == 2


@pytest.mark.parametrize("as_its_turn_comes", [False, True], ids=["waiting", "its-turn"])
async def test_a_cancelled_borrow_leaves_its_turn_to_the_next(as_its_turn_comes):
    # when
    served, stats = await order_served_without_a_cancelled_one(
        await open_driver(), as_its_turn_comes=as_its_turn_comes
    )
    # then
    assert served == [1, 2]
    assert stats == PoolStats(in_use=0, idle=1, waiting=0)


async def test_a_borrow_that_timed_out_does_not_hold_up_the_next():
    # when
    error, served = await order_served_after_a_timeout(await open_driver(wait=0.1))
    # then
    assert type(error) is OperationalError
    assert "timed out after 0.1s" in str(error)
    assert served == ["second"]


@pytest.mark.parametrize("step", ["connect", "ping", "reset"])
async def test_a_failed_borrow_gives_its_turn_back(step):
    # when
    served = await borrow_after_one_that_failed(step)
    # then
    assert served == ["next"]


async def test_close_ends_the_waiting_borrows_at_once():
    # when
    outcome = await close_while_borrows_wait()
    # then: not when the borrowed connection comes back or close() gives up on it
    assert list(map(type, outcome.errors)) == [OperationalError, OperationalError]
    assert "is closed" in str(outcome.errors[0])
    assert outcome.waited < 0.2


async def test_a_borrow_that_outlives_close_takes_no_turn_of_the_next_pool():
    # when
    outcome = await close_while_borrows_wait()
    # then
    assert outcome.served_after_reopening == ["reopened"]


async def test_a_borrow_that_outlives_close_gives_the_next_pool_no_turn():
    # when
    outcome = await close_while_borrows_wait()
    # then
    assert outcome.overtook_after_reopening == 0

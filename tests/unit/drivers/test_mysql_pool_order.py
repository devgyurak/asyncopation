"""Borrows of `MySQLDriver` get a connection in the order they asked for it (#115, ADR-0001 Decision 8)."""

import asyncio

import pytest
from django.db import OperationalError

from asyncopation.drivers.base import PoolStats
from tests.support.mysql_pool_order import (
    borrow_after_one_that_failed,
    borrows_at_the_same_time,
    borrows_that_overtook_a_waiting_one,
    borrows_while_the_pool_grows,
    close_while_borrows_wait,
    open_driver,
    order_served,
    order_served_after_a_timeout,
    order_served_without_a_cancelled_one,
    reopen_while_an_old_borrow_goes_on,
)


async def test_a_later_borrow_does_not_overtake_a_waiting_one():
    # given
    driver = await open_driver()
    # when
    overtook = await borrows_that_overtook_a_waiting_one(driver)
    # then
    assert overtook == 0


@pytest.mark.parametrize("connections", [1, 2])
async def test_waiting_borrows_are_served_in_the_order_they_came(connections):
    # given
    driver = await open_driver(size=connections)
    # when
    served = await order_served(driver, connections=connections)
    # then
    assert served == [0, 1, 2, 3, 4]


async def test_every_connection_of_the_pool_can_be_borrowed():
    # given: more than min_size
    driver = await open_driver(size=3)
    # when
    borrowed = await borrows_at_the_same_time(driver, 3)
    # then
    assert borrowed == 3


async def test_borrows_are_all_served_while_the_pool_opens_a_connection():
    # when
    served, borrowed_at_once = await borrows_while_the_pool_grows()
    # then: their order is asyncmy's there (ADR-0001 Decision 8)
    assert served == {0, 1, "late"}
    assert borrowed_at_once == 3


@pytest.mark.parametrize("as_its_turn_comes", [False, True], ids=["waiting", "its-turn"])
async def test_a_cancelled_borrow_leaves_its_turn_to_the_next(as_its_turn_comes):
    # given
    driver = await open_driver()
    # when
    served, stats = await order_served_without_a_cancelled_one(
        driver, as_its_turn_comes=as_its_turn_comes
    )
    overtook = await borrows_that_overtook_a_waiting_one(driver)
    # then: one turn, not two, or a later borrow would overtake
    assert served == [1, 2]
    assert stats == PoolStats(in_use=0, idle=1, waiting=0)
    assert overtook == 0


async def test_a_borrow_that_timed_out_does_not_hold_up_the_next():
    # given
    driver = await open_driver(wait=0.4)
    # when
    error, served = await order_served_after_a_timeout(driver)
    overtook = await borrows_that_overtook_a_waiting_one(driver)
    # then
    assert type(error) is OperationalError
    assert "timed out after 0.4s" in str(error)
    assert served == ["second"]
    assert overtook == 0


@pytest.mark.parametrize(
    ("step", "error"),
    [
        ("connect", OSError),
        ("ping", asyncio.CancelledError),
        ("reset", OSError),
        ("give-back", OSError),
    ],
)
async def test_a_failed_borrow_gives_back_one_turn(step, error):
    # when
    outcome = await borrow_after_one_that_failed(step)
    # then: with none the next borrow would wait for ever, with two a later one would overtake
    assert outcome.first is error
    assert outcome.served == ["next"]
    assert outcome.overtook == 0


async def test_close_ends_the_waiting_borrows_before_the_borrowed_connection_is_back():
    # given
    driver = await open_driver()
    # when
    outcome = await close_while_borrows_wait(driver)
    # then
    assert list(map(type, outcome.errors)) == [OperationalError, OperationalError]
    assert "is closed" in str(outcome.errors[0])
    assert outcome.before_close_returned is True


async def test_a_borrow_that_outlives_close_has_no_turn_of_the_next_pool():
    # when
    served, overtook = await reopen_while_an_old_borrow_goes_on()
    # then: it neither takes one nor gives one back
    assert served == ["reopened"]
    assert overtook == 0

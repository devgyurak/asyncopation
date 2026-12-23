"""A cancelled statement discards its connection (asyncmy closes it) and the pool recovers; the
server still runs the statement to its end, so a cancelled autocommit write commits."""

import pytest

from asyncopation.drivers.base import PoolStats
from tests.support.backends import CANCELLED_STATEMENT_RUNS_ON, CLIENT_OWNS_BACKEND
from tests.support.mysql_contract_failures import (
    cancel_a_write_in_begin,
    cancel_after_own_thread_killed,
    cancel_during_commit,
    cancel_during_stream_drain,
    cancel_in_raw_begin,
)
from tests.support.mysql_env import MYSQL_FAMILY
from tests.support.mysql_scenarios import (
    cancel_an_autocommit_write,
    cancel_during_sleep,
    rollback_after_cancel_in_transaction,
)

pytestmark = MYSQL_FAMILY

TRANSACTIONAL = pytest.mark.parametrize("transactional", [False, True], ids=["autocommit", "txn"])


@TRANSACTIONAL
async def test_cancelled_statement_propagates_cancelled_error(driver, transactional):
    # when
    outcome = await cancel_during_sleep(driver, transactional=transactional)
    # then
    assert outcome.cancelled is True


@TRANSACTIONAL
async def test_cancelled_statement_discards_the_connection(single_driver, transactional):
    # when
    outcome = await cancel_during_sleep(single_driver, transactional=transactional)
    # then
    assert outcome.next_id != outcome.held_id


@TRANSACTIONAL
async def test_cancelled_statement_leaves_nothing_in_use(driver, transactional):
    # when
    outcome = await cancel_during_sleep(driver, transactional=transactional)
    # then
    assert outcome.after.in_use == 0
    assert outcome.after.waiting == 0


@TRANSACTIONAL
async def test_pool_refills_after_a_cancelled_statement(single_driver, transactional):
    # when
    outcome = await cancel_during_sleep(single_driver, transactional=transactional)
    # then
    assert outcome.final == PoolStats(in_use=0, idle=1, waiting=0)


@TRANSACTIONAL
async def test_connection_borrowed_after_cancellation_is_healthy(driver, transactional):
    # when
    outcome = await cancel_during_sleep(driver, transactional=transactional)
    # then
    assert outcome.next_rows == [(1,)]
    assert outcome.next_autocommit == 1


async def test_rollback_after_a_cancel_inside_a_transaction_is_a_no_op(single_driver):
    # when
    outcome = await rollback_after_cancel_in_transaction(single_driver)
    # then
    assert outcome.rollback_error is None


async def test_the_next_borrow_after_a_rollback_following_a_cancel_is_healthy(single_driver):
    # when
    outcome = await rollback_after_cancel_in_transaction(single_driver)
    # then
    assert outcome.next_rows == [(1,)]
    assert outcome.next_autocommit == 1
    assert outcome.final == PoolStats(in_use=0, idle=1, waiting=0)


@CANCELLED_STATEMENT_RUNS_ON
async def test_a_cancelled_autocommit_write_still_commits_on_the_mysql_family(driver, scratch):
    # asyncmy closes the socket on cancel and sends no KILL QUERY (ADR-0003 Decision 7)
    # when
    outcome = await cancel_an_autocommit_write(driver, scratch)
    # then
    assert outcome.cancelled is True
    assert outcome.running_right_after is True
    assert outcome.qty_after == 1


# The cases below are the MySQL/MariaDB twins of tests/integration/drivers/
# test_postgresql_cancellation.py. A cancelled COMMIT may still be finished by the server (no KILL,
# ADR-0003 Decision 7), so no test asserts whether its row was kept.
async def test_cancel_during_commit_ends_cancelled_and_discards_the_connection(
    single_driver, scratch
):
    # when
    outcome = await cancel_during_commit(single_driver, scratch)
    # then
    assert outcome.reached is True
    assert outcome.cancelled is True
    assert outcome.next_id != outcome.held_id


@CLIENT_OWNS_BACKEND
async def test_cancel_during_commit_ends_the_servers_thread(single_driver, scratch):
    # when
    outcome = await cancel_during_commit(single_driver, scratch)
    # then
    assert (outcome.reached, outcome.held_thread_ended) == (True, True)


async def test_cancel_during_commit_replaces_the_connection(single_driver, scratch):
    # when
    outcome = await cancel_during_commit(single_driver, scratch)
    # then
    assert outcome.next_rows == [(1,)]
    assert outcome.next_autocommit == 1
    assert outcome.final == PoolStats(in_use=0, idle=1, waiting=0)


async def test_cancel_during_the_drain_of_a_left_stream_discards_the_connection(single_driver):
    # when
    outcome = await cancel_during_stream_drain(single_driver)
    # then
    assert outcome.reached is True
    assert outcome.cancelled is True
    assert outcome.held_thread_ended is True
    assert outcome.next_id != outcome.held_id


async def test_cancel_during_the_drain_of_a_left_stream_settles_the_pool(single_driver):
    # when
    outcome = await cancel_during_stream_drain(single_driver)
    # then
    assert outcome.next_rows == [(1,)]
    assert outcome.final == PoolStats(in_use=0, idle=1, waiting=0)


async def test_cancellation_is_not_masked_when_cleanup_fails(single_driver):
    # when
    outcome = await cancel_after_own_thread_killed(single_driver)
    # then
    assert outcome.killed is True
    assert outcome.cancelled is True
    assert outcome.error is None


async def test_pool_settles_after_a_cancel_whose_cleanup_failed(single_driver):
    # when
    outcome = await cancel_after_own_thread_killed(single_driver)
    # then
    assert outcome.after.in_use == 0
    assert outcome.after.waiting == 0
    assert outcome.next_rows == [(1,)]
    assert outcome.final == PoolStats(in_use=0, idle=1, waiting=0)


async def test_a_write_cancelled_inside_begin_is_rolled_back(single_driver, scratch):
    # when: the UPDATE itself is cancelled while the server runs it
    outcome = await cancel_a_write_in_begin(single_driver, scratch)
    # then: the server finished it, then rolled the transaction back with the closed session
    assert outcome.cancelled is True
    assert outcome.held_thread_ended is True
    assert outcome.qty_after == 0


async def test_cancelled_raw_begin_is_rolled_back(single_driver, scratch):
    # when
    outcome = await cancel_in_raw_begin(single_driver, scratch)
    # then
    assert outcome.cancelled is True
    assert outcome.seen_uncommitted == 1
    assert outcome.held_thread_ended is True
    assert outcome.rows_left == 0


async def test_the_next_borrower_after_a_cancelled_raw_begin_is_in_autocommit(
    single_driver, scratch
):
    # when
    outcome = await cancel_in_raw_begin(single_driver, scratch)
    # then
    assert outcome.next_id != outcome.held_id
    assert outcome.next_autocommit == 1
    assert outcome.next_in_transaction == 0

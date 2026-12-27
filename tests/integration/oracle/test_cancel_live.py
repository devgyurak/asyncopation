"""Cancels at random and at chosen moments of every kind of call, on a server (ADR-0024 Decision 7 and Validation)."""

import asyncio

import pytest

from tests.support.oracle_live import (
    cancel_storm,
    close_under_load,
    half_done_transactions,
    half_written_batches,
)

pytestmark = pytest.mark.usefixtures("table")

# Each kind of call, and the methods that a cancel must have hit at least once.
PARTS = {
    "statement": {"execute"},
    "returning": {"execute"},
    "PL/SQL": {"execute"},
    "rows": {"fetch_all"},
    "rows and an error": {"fetch_all"},
    "stream": {"stream"},
    "transaction": {"execute", "savepoint", "rollback_to_savepoint", "commit"},
    "rollback": {"execute", "rollback"},
    "return with an open transaction": {"execute", "return"},
}


@pytest.mark.parametrize("times", [1, 2], ids=["once", "twice"])
@pytest.mark.parametrize(("call", "parts"), list(PARTS.items()), ids=list(PARTS))
def test_cancels_leave_no_wrong_answer_no_half_transaction_and_no_call(call, parts, times):
    # when
    storm = asyncio.run(cancel_storm(call, times=times, aims=parts))
    # then
    assert storm.damage == {}
    assert storm.cancelled - storm.aimed.total() > 20  # those at random moments
    assert parts - (+storm.aimed).keys() == set()
    assert parts & (storm.hit - storm.aimed).keys() != set()  # a random one met the call, too
    assert half_done_transactions() == []


@pytest.mark.parametrize("call", ["statement", "returning", "rows", "stream"])
def test_a_cancel_outside_a_transaction_can_keep_the_connection(call):
    # when
    storm = asyncio.run(cancel_storm(call, times=1))
    # then
    assert (storm.damage, storm.kept > 0) == ({}, True)


@pytest.mark.parametrize("times", [1, 2], ids=["once", "twice"])
def test_a_cancelled_batch_writes_all_its_rows_or_none(times):
    # when
    storm = asyncio.run(cancel_storm("batch", times=times))
    # then
    assert (storm.damage, storm.hit["execute_many"] > 20) == ({}, True)
    assert half_written_batches() == []


@pytest.mark.parametrize("times", [1, 2], ids=["once", "twice"])
@pytest.mark.parametrize(
    ("reconnect", "health_checks"),
    [pytest.param(True, False, id="connect"), pytest.param(False, True, id="health check")],
)
def test_cancels_while_a_connection_is_borrowed_leave_nothing(times, reconnect, health_checks):
    # when
    storm = asyncio.run(
        cancel_storm("rows", times=times, reconnect=reconnect, health_checks=health_checks)
    )
    # then
    assert storm.damage == {}
    assert storm.cancelled > 20


def test_closing_under_load_ends_and_leaves_no_call():
    # when
    took, outcomes, calls_left = asyncio.run(close_under_load())
    # then: 5 s for the connection that is not given back; the waiting tasks end first, then those with a connection
    assert (5 <= took < 7, calls_left) == (True, 0)
    assert outcomes == {
        "OperationalError: the connection pool of 'default' is closed",
        "RuntimeError: OracleDriver is not open",
    }
    assert half_done_transactions() == []

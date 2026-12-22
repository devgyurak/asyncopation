"""A quiet stream close that the server ends with an error (ADR-0003 Decision 5 (d), amended
2026-12-01, revised by the maintainer decisions of 2026-12-05 and 2026-12-06): only the statement
time limit or KILL QUERY (3024 / 1969 / 1317) keeps the connection, and with it a transaction; any
other error discards the connection, a lock wait timeout (1205) included, in or outside a
transaction, and inside a `begin()` transaction the close raises a disconnect-class error, whatever
the cursor. Every close counts as draining while it runs."""

import pytest

from asyncopation.drivers.mysql.errors import _DrainAbandoned
from tests.support.mysql_fake_drain import quiet_drain_ended_by

STATEMENT_ONLY_CODES = [
    pytest.param(3024, id="max_execution_time"),
    pytest.param(1969, id="max_statement_time"),
    pytest.param(1317, id="kill-query"),
]
LOSING_CODES = [
    pytest.param(1213, id="deadlock"),
    pytest.param(1205, id="lock-wait-timeout"),
    pytest.param(2013, id="lost-connection"),
]
STATEMENT_ONLY = pytest.mark.parametrize("code", STATEMENT_ONLY_CODES)
LOSING = pytest.mark.parametrize("code", LOSING_CODES)
TRANSACTIONS = pytest.mark.parametrize("transaction", ["begin", "autocommit-off", "sql", "none"])
BEGUN = pytest.mark.parametrize("transaction", ["begin", "autocommit-off"])
CURSORS = pytest.mark.parametrize("cursor", ["unbuffered", "buffered"])


@STATEMENT_ONLY
@TRANSACTIONS
async def test_a_server_limit_ending_a_quiet_drain_raises_nothing(code, transaction):
    # when
    outcome = await quiet_drain_ended_by(code, transaction=transaction)
    # then
    assert outcome.error is None


@STATEMENT_ONLY
@TRANSACTIONS
async def test_a_server_limit_ending_a_quiet_drain_keeps_the_connection(code, transaction):
    # when
    outcome = await quiet_drain_ended_by(code, transaction=transaction)
    # then
    assert outcome.discarded is False


@STATEMENT_ONLY
async def test_a_server_limit_ending_a_quiet_drain_asks_nothing_of_the_server(code):
    # when
    outcome = await quiet_drain_ended_by(code)
    # then
    assert outcome.statements == []  # the code decides, not a fresh read of the session's state


@LOSING
@BEGUN
async def test_any_other_error_ending_a_quiet_drain_loses_the_transaction(code, transaction):
    # when
    outcome = await quiet_drain_ended_by(code, transaction=transaction)
    # then
    assert type(outcome.error) is _DrainAbandoned


@LOSING
async def test_the_lost_transaction_error_names_the_drain(code):
    # when
    outcome = await quiet_drain_ended_by(code)
    # then
    assert "closing a stream left open inside a transaction failed" in str(outcome.error)


@LOSING
async def test_the_lost_transaction_error_is_raised_from_the_server_s(code):
    # when
    outcome = await quiet_drain_ended_by(code)
    # then
    assert outcome.cause_args[0] == code


@LOSING
@TRANSACTIONS
async def test_any_other_error_ending_a_quiet_drain_discards_the_connection(code, transaction):
    # when
    outcome = await quiet_drain_ended_by(code, transaction=transaction)
    # then
    assert outcome.discarded is True


@pytest.mark.parametrize("code", [*STATEMENT_ONLY_CODES, *LOSING_CODES])
@TRANSACTIONS
@CURSORS
async def test_a_quiet_drain_ended_by_the_server_is_no_longer_counted_as_draining(
    code, transaction, cursor
):
    # when
    outcome = await quiet_drain_ended_by(code, transaction=transaction, cursor=cursor)
    # then
    assert outcome.draining == 0


@CURSORS
async def test_a_stream_close_counts_as_draining_while_it_runs(cursor):
    # when
    outcome = await quiet_drain_ended_by(1213, cursor=cursor)
    # then
    assert outcome.draining_while_closing == 1  # a buffered close reads a call's further results


@pytest.mark.parametrize("transaction", ["sql", "none"])
async def test_a_deadlock_ending_a_quiet_drain_without_a_begin_transaction_raises_nothing(
    transaction,
):
    # when
    outcome = await quiet_drain_ended_by(1213, transaction=transaction)
    # then
    assert outcome.error is None  # nothing the driver began was lost; the session is gone


@TRANSACTIONS
async def test_a_listed_code_on_an_error_the_server_did_not_report_discards_the_connection(
    transaction,
):
    # when
    outcome = await quiet_drain_ended_by(1317, transaction=transaction, error="internal")
    # then
    assert outcome.discarded is True


async def test_an_error_without_an_errno_ending_a_quiet_drain_loses_the_transaction():
    # when
    outcome = await quiet_drain_ended_by(0, error="bare")
    # then
    assert type(outcome.error) is _DrainAbandoned


async def test_an_error_without_an_errno_ending_a_quiet_drain_discards_the_connection():
    # when
    outcome = await quiet_drain_ended_by(0, error="bare")
    # then
    assert outcome.discarded is True


@LOSING
@BEGUN
async def test_a_buffered_cursor_s_failing_quiet_close_loses_the_transaction(code, transaction):
    # when
    outcome = await quiet_drain_ended_by(code, transaction=transaction, cursor="buffered")
    # then
    assert type(outcome.error) is _DrainAbandoned  # it read the results of a multi-result call


@LOSING
@pytest.mark.parametrize("transaction", ["sql", "none"])
async def test_a_buffered_cursor_s_failing_quiet_close_outside_a_begin_transaction_raises_nothing(
    code, transaction
):
    # when
    outcome = await quiet_drain_ended_by(code, transaction=transaction, cursor="buffered")
    # then
    assert outcome.error is None


@LOSING
@TRANSACTIONS
async def test_a_buffered_cursor_s_failing_quiet_close_discards_the_connection(code, transaction):
    # when
    outcome = await quiet_drain_ended_by(code, transaction=transaction, cursor="buffered")
    # then
    assert outcome.discarded is True


@STATEMENT_ONLY
@TRANSACTIONS
async def test_a_server_limit_ending_a_buffered_cursor_s_quiet_close_raises_nothing(
    code, transaction
):
    # when
    outcome = await quiet_drain_ended_by(code, transaction=transaction, cursor="buffered")
    # then
    assert outcome.error is None


@STATEMENT_ONLY
@TRANSACTIONS
async def test_a_server_limit_ending_a_buffered_cursor_s_quiet_close_keeps_the_connection(
    code, transaction
):
    # when
    outcome = await quiet_drain_ended_by(code, transaction=transaction, cursor="buffered")
    # then
    assert outcome.discarded is False


@CURSORS
async def test_a_cancelled_close_aborts_the_transport(cursor):
    # when: a buffered close may be reading a call's further results
    outcome = await quiet_drain_ended_by(0, error="cancelled", cursor=cursor)
    # then
    assert outcome.transport_aborts == 1

"""A transaction with an unbuffered stream open (ADR-0003 Decision 5, amended 2026-12-01):
`rollback()` discards the connection instead of draining unless the stream reached its end; inside
a transaction the drain has no total bound unless the task is being cancelled, logs one WARNING
past the bound, and a capped drain raises a disconnect-class error; a rollback while another task
drains writes nothing on the connection.

A quiet close (the body failed) whose drain the server ends with an error keeps the connection,
and the transaction on it, only for the statement time limit (`max_execution_time` /
`max_statement_time`) or `KILL QUERY`; any other error discards the connection and, inside a
`begin()` transaction, loses the transaction, whatever the cursor: a buffered cursor's close
reads the further results of a call that returned several (Decision 5 (d), revised 2026-12-05 and
2026-12-06). Every close counts as draining, so the connection's return aborts a connection whose
buffered close another task still runs (Decision 5 (e))."""

import pytest
from django.db import OperationalError

from asyncopation.drivers.mysql.errors import _DrainAbandoned
from tests.support.live_backend import (
    FIVE_SECOND_DRAIN_SQL,
    LOWERED_BOUND,
    SHORT_STREAM_SQL,
    interrupted_sql,
)
from tests.support.mysql_env import MYSQL_FAMILY
from tests.support.mysql_stream_rollback import (
    ONE_SECOND_SECOND_RESULT,
    SLOW_SECOND_RESULT,
    abandon_a_stream,
    buffered_call_failing_after_its_first_result,
    cancelled_discard,
    explicit_close_elsewhere_at_rollback_and_return,
    leave_a_slow_stream_in_a_transaction,
    return_while_another_task_drains,
    rollback_after_a_finished_drain,
    rollback_while_another_task_drains,
    rollback_with_an_open_stream,
)

pytestmark = MYSQL_FAMILY

LONG_CLOSE_WARNING = (
    "asyncopation: closing a MySQL/MariaDB stream left open inside a transaction has taken more "
    "than "
)


async def test_a_rollback_with_an_unread_stream_replaces_the_connection_without_a_warning(
    single_driver, scratch
):
    # when
    outcome = await rollback_with_an_open_stream(single_driver, scratch, read="partly")
    # then
    assert outcome.error is None
    assert outcome.warned == []
    assert outcome.same_connection is False


async def test_a_rollback_with_an_unread_stream_does_not_drain_and_rolls_back(
    single_driver, scratch
):
    # when
    outcome = await rollback_with_an_open_stream(single_driver, scratch, read="partly")
    # then
    assert outcome.elapsed < 0.5
    assert outcome.committed == []


async def test_a_rollback_with_an_unread_stream_aborts_the_transport(single_driver, scratch):
    # when
    outcome = await rollback_with_an_open_stream(single_driver, scratch, read="partly")
    # then
    assert (outcome.aborts, outcome.writes) == (1, 0)


async def test_a_rollback_with_a_stream_read_to_its_end_is_sent_on_the_same_connection(
    single_driver, scratch
):
    # when
    outcome = await rollback_with_an_open_stream(single_driver, scratch, read="to_end")
    # then
    assert outcome.writes > 0  # the ROLLBACK packet
    assert outcome.in_transaction_after is False
    assert outcome.aborts == 0


@pytest.mark.parametrize("how", ["cancelled-in-transaction", "failed-outside"])
async def test_an_abandoned_stream_aborts_the_connection_without_writing(single_driver, how):
    # when
    outcome = await abandon_a_stream(single_driver, how=how)
    # then
    assert outcome.error is None  # the exit raised nothing of its own: the body's failure goes on
    assert (outcome.aborts, outcome.writes) == (1, 0)
    assert outcome.same_connection is False


@pytest.mark.parametrize("how", ["cancelled-in-transaction-at-end", "failed-outside-at-end"])
async def test_an_abandoned_stream_read_to_its_end_keeps_the_connection(single_driver, how):
    # when
    outcome = await abandon_a_stream(single_driver, how=how)
    # then
    assert (outcome.aborts, outcome.same_connection) == (0, True)


async def test_returning_a_connection_another_task_drains_aborts_it(single_driver, scratch):
    # when
    outcome = await return_while_another_task_drains(single_driver, scratch)
    # then
    assert outcome.aborts == 1
    assert outcome.return_seconds < 0.5  # the drain alone takes about 5 s
    assert (outcome.closer_error, outcome.draining_left) == (None, 0)
    assert outcome.closer_seconds < 1.0


async def test_returning_a_connection_another_task_drains_never_hands_it_out_again(
    single_driver, scratch
):
    # when
    outcome = await return_while_another_task_drains(single_driver, scratch)
    # then
    assert outcome.same_connection is False
    assert outcome.committed == []


async def test_returning_a_connection_another_task_reads_a_call_s_later_results_from_aborts_it(
    single_no_cursor_driver, scratch, two_result_calls
):
    # when: a buffered close reads the slow second result of a call
    outcome = await return_while_another_task_drains(
        single_no_cursor_driver, scratch, sql=f"CALL {SLOW_SECOND_RESULT}()"
    )
    # then
    assert outcome.aborts == 1
    assert outcome.return_seconds < 0.5  # reading the second result alone takes about 5 s
    assert (outcome.closer_error, outcome.draining_left) == (None, 0)
    assert outcome.closer_seconds < 1.0


async def test_a_connection_whose_buffered_close_another_task_runs_is_never_handed_out_again(
    single_no_cursor_driver, scratch, two_result_calls
):
    # when
    outcome = await return_while_another_task_drains(
        single_no_cursor_driver, scratch, sql=f"CALL {SLOW_SECOND_RESULT}()"
    )
    # then
    assert outcome.same_connection is False
    assert outcome.committed == []


async def test_a_rollback_while_another_task_reads_a_call_s_later_results_writes_nothing(
    single_no_cursor_driver, scratch, two_result_calls
):
    # when: a buffered close reads the slow second result of a call
    outcome = await rollback_while_another_task_drains(
        single_no_cursor_driver, scratch, sql=f"CALL {ONE_SECOND_SECOND_RESULT}()"
    )
    # then: aborted, nothing written, and the other task's close ended
    assert (outcome.aborts, outcome.writes_during_rollback) == (1, 0)
    assert (outcome.rollback_error, outcome.closer_error) == (None, None)
    assert outcome.committed == []


async def test_a_buffered_close_past_the_bound_logs_one_warning(
    single_no_cursor_driver, scratch, monkeypatch, two_result_calls
):
    # when: inside a transaction the close of a call reads its slow second result
    outcome = await leave_a_slow_stream_in_a_transaction(
        single_no_cursor_driver,
        scratch,
        monkeypatch,
        how="error",
        sql=f"CALL {ONE_SECOND_SECOND_RESULT}()",
    )
    # then
    assert len(outcome.warnings) == 1
    assert outcome.warnings[0].startswith(LONG_CLOSE_WARNING)
    assert outcome.committed == ["a"]


async def test_a_deadlock_in_a_buffered_call_s_later_results_loses_the_begin_transaction(
    single_no_cursor_driver, two_result_calls
):
    # when
    outcome = await buffered_call_failing_after_its_first_result(single_no_cursor_driver, 1213)
    # then
    assert type(outcome.error) is _DrainAbandoned
    assert outcome.connected is False


async def test_a_time_limit_in_a_buffered_call_s_later_results_keeps_the_connection(
    single_no_cursor_driver, two_result_calls
):
    # when: 3024 raised by the call itself (MySQL's limit does not apply to CALL)
    outcome = await buffered_call_failing_after_its_first_result(single_no_cursor_driver, 3024)
    # then
    assert outcome.connected is True


async def test_a_time_limit_in_a_buffered_call_s_later_results_lets_the_body_s_error_win(
    single_no_cursor_driver, two_result_calls
):
    # when
    outcome = await buffered_call_failing_after_its_first_result(single_no_cursor_driver, 3024)
    # then
    assert type(outcome.error) is ValueError


@pytest.mark.parametrize(
    ("read", "kept"), [("to_end", True), ("exact_chunk", False)], ids=["short-read", "full-read"]
)
async def test_a_rollback_keeps_the_connection_only_when_the_stream_reached_its_end(
    single_driver, scratch, read, kept
):
    # when
    outcome = await rollback_with_an_open_stream(single_driver, scratch, read=read)
    # then
    assert outcome.error is None
    assert outcome.warned == []
    assert outcome.same_connection is kept
    assert outcome.committed == []


@pytest.mark.parametrize("how", ["break", "error"])
async def test_a_drain_in_a_transaction_has_no_total_bound(
    single_driver, scratch, monkeypatch, how
):
    # when
    outcome = await leave_a_slow_stream_in_a_transaction(
        single_driver, scratch, monkeypatch, how=how
    )
    # then
    assert outcome.error is None
    assert outcome.committed == ["a"]
    assert outcome.same_connection is True
    assert outcome.elapsed > 0.5


@pytest.mark.parametrize("how", ["break", "error"])
async def test_a_drain_past_the_bound_logs_one_warning(single_driver, scratch, monkeypatch, how):
    # when
    outcome = await leave_a_slow_stream_in_a_transaction(
        single_driver, scratch, monkeypatch, how=how
    )
    # then
    assert len(outcome.warnings) == 1
    assert outcome.warnings[0].startswith(LONG_CLOSE_WARNING)
    assert outcome.warned_in_a_task == [False]  # a loop timer, not a task
    assert outcome.warned_after[0] >= LOWERED_BOUND * 0.9  # not before the bound


@pytest.mark.parametrize("how", ["break", "error"])
async def test_a_drain_in_a_cancelling_task_is_capped_with_a_disconnect_error(
    single_driver, scratch, monkeypatch, how
):
    # when
    outcome = await leave_a_slow_stream_in_a_transaction(
        single_driver, scratch, monkeypatch, how=how, cancelling=True, sql=FIVE_SECOND_DRAIN_SQL
    )
    # then
    assert isinstance(outcome.error, OperationalError)
    assert outcome.disconnect is True
    assert outcome.elapsed < 2.0


@pytest.mark.parametrize("how", ["break", "error"])
async def test_a_capped_drain_loses_the_transaction_and_the_connection(
    single_driver, scratch, monkeypatch, how
):
    # when
    outcome = await leave_a_slow_stream_in_a_transaction(
        single_driver, scratch, monkeypatch, how=how, cancelling=True, sql=FIVE_SECOND_DRAIN_SQL
    )
    # then
    assert outcome.same_connection is False
    assert outcome.committed == []
    assert outcome.warnings == []  # the drain was given up, not left running


@pytest.mark.parametrize("how", ["break", "error"])
async def test_a_capped_drain_aborts_the_transport(single_driver, scratch, monkeypatch, how):
    # when
    outcome = await leave_a_slow_stream_in_a_transaction(
        single_driver, scratch, monkeypatch, how=how, cancelling=True, sql=FIVE_SECOND_DRAIN_SQL
    )
    # then
    assert outcome.aborts >= 1  # asyncmy's own close on the cancelled read is a graceful one


async def test_a_drain_in_a_transaction_opened_with_sql_has_no_total_bound(
    single_driver, scratch, monkeypatch
):
    # when
    outcome = await leave_a_slow_stream_in_a_transaction(
        single_driver, scratch, monkeypatch, how="break", raw_sql=True
    )
    # then
    assert outcome.error is None
    assert outcome.committed == ["a"]
    assert outcome.elapsed > 0.5


async def test_a_time_limit_ending_a_quiet_drain_keeps_the_transaction(
    single_driver, scratch, monkeypatch
):
    # when
    outcome = await leave_a_slow_stream_in_a_transaction(
        single_driver,
        scratch,
        monkeypatch,
        how="error",  # the body error is handled; the close is quiet
        sql=interrupted_sql(FIVE_SECOND_DRAIN_SQL, 0.7),
    )
    # then
    assert outcome.error is None
    assert outcome.committed == ["a"]


async def test_a_time_limit_ending_a_quiet_drain_keeps_the_connection(
    single_driver, scratch, monkeypatch
):
    # when
    outcome = await leave_a_slow_stream_in_a_transaction(
        single_driver,
        scratch,
        monkeypatch,
        how="error",  # the body error is handled; the close is quiet
        sql=interrupted_sql(FIVE_SECOND_DRAIN_SQL, 0.7),
    )
    # then
    assert outcome.same_connection is True
    assert outcome.aborts == 0


async def test_a_server_error_ending_a_drain_after_break_is_raised(
    single_driver, scratch, monkeypatch
):
    # when
    outcome = await leave_a_slow_stream_in_a_transaction(
        single_driver,
        scratch,
        monkeypatch,
        how="break",
        sql=interrupted_sql(FIVE_SECOND_DRAIN_SQL, 0.7),
    )
    # then
    assert isinstance(outcome.error, OperationalError)
    assert outcome.disconnect is False


async def test_a_server_error_ending_a_drain_after_break_keeps_the_connection(
    single_driver, scratch, monkeypatch
):
    # when
    outcome = await leave_a_slow_stream_in_a_transaction(
        single_driver,
        scratch,
        monkeypatch,
        how="break",
        sql=interrupted_sql(FIVE_SECOND_DRAIN_SQL, 0.7),
    )
    # then
    assert outcome.same_connection is True
    assert outcome.committed == []  # not committed after the error; the pool return rolled back


async def test_a_drain_within_the_bound_logs_no_warning(single_driver, scratch, monkeypatch):
    # when
    outcome = await leave_a_slow_stream_in_a_transaction(
        single_driver, scratch, monkeypatch, how="break", sql=SHORT_STREAM_SQL, linger=0.4
    )
    # then
    assert outcome.warnings == []
    assert outcome.committed == ["a"]


async def test_a_rollback_after_a_finished_drain_keeps_the_connection(single_driver, scratch):
    # when
    outcome = await rollback_after_a_finished_drain(single_driver, scratch)
    # then
    assert outcome.error is None
    assert outcome.same_connection is True
    assert outcome.committed == []


async def test_a_cancelled_discard_still_closes_the_connection(single_driver):
    # when
    propagated, still_open = await cancelled_discard(single_driver)
    # then
    assert (propagated, still_open) == (True, False)


async def test_a_rollback_while_another_task_drains_writes_nothing(single_driver, scratch):
    # when
    outcome = await rollback_while_another_task_drains(single_driver, scratch)
    # then
    assert (outcome.rollback_error, outcome.closer_error) == (None, None)
    assert outcome.writes_during_rollback == 0
    assert outcome.aborts == 1
    assert outcome.committed == []


async def test_an_explicit_close_elsewhere_ended_by_the_rollback_raises_the_lost_connection(
    single_driver, scratch
):
    # when
    error = await explicit_close_elsewhere_at_rollback_and_return(single_driver, scratch)
    # then: classified on the connection it read, not on the wrapper already returned to the pool
    assert isinstance(error, OperationalError)
    assert single_driver.is_disconnect(error) is True


async def test_the_driver_reports_rollback_discards_open_streams_when_it_streams_unbuffered(
    driver, no_cursor_driver
):
    # when
    unbuffered = driver.capabilities.rollback_discards_open_streams
    buffered = no_cursor_driver.capabilities.rollback_discards_open_streams
    # then
    assert (unbuffered, buffered) == (True, False)


async def test_a_rollback_with_a_buffered_stream_open_is_sent_and_keeps_the_connection(
    no_cursor_driver, scratch
):
    # when
    outcome = await rollback_with_an_open_stream(no_cursor_driver, scratch, read="partly")
    # then
    assert outcome.error is None
    assert outcome.same_connection is True
    assert outcome.committed == []

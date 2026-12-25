"""Cancellation and lost backends behind PgBouncer (issue #89; ADR-0001 6b/6c, ADR-0003 D7).

The client side of the cancel contract is what the driver controls; the server side (does the
statement stop, does the backend end, who gets it next) is what the proxy changes.
"""

import pytest
from django.db import InternalError, OperationalError

from asyncopation.drivers.base import PoolStats
from tests.support.backends import (
    PGBOUNCER_ONLY,
    PGBOUNCER_SESSION_ONLY,
    PGBOUNCER_TRANSACTION_ONLY,
)
from tests.support.drivers import cancel_during_sleep
from tests.support.executors.live import terminate_pinned_backend
from tests.support.proxy import (
    CancelBeside,
    DiscardAftermath,
    StaleCancel,
    cancel_beside_another_client,
    cancel_in_transaction,
    discard_aftermath,
    stale_cancel,
    terminate_inside_a_transaction,
    terminate_then_transaction,
)

pytestmark = PGBOUNCER_ONLY

# psycopg's message for the lazy BEGIN after PgBouncer forwarded the server's FATAL
TWO_RESULTS_FOR_BEGIN = "received 2 results from command 'BEGIN'"
# ... and for a COMMIT after the backend of an open transaction was terminated
TWO_RESULTS_FOR_COMMIT = "received 2 results from command 'COMMIT'"
ADMIN_SHUTDOWN = "terminating connection due to administrator command"
# A placeholder setting after DISCARD ALL (RESET ALL): still defined in the session, empty
RESET_SETTING = ""


# --------------------------------------------------------------------------- both modes
async def test_cancel_in_autocommit_stops_the_statement_on_the_server(single_driver):
    # when
    outcome = await cancel_during_sleep(single_driver)
    # then: psycopg's cancel request reaches the backend running the statement
    assert outcome.cancelled is True
    assert outcome.statement_stopped is True


async def test_after_a_cancel_in_autocommit_the_next_borrow_is_usable_and_idle(single_driver):
    # when
    outcome = await cancel_during_sleep(single_driver)
    # then
    assert (outcome.next_rows, outcome.next_in_transaction) == ([(1,)], False)


async def test_cancel_in_autocommit_keeps_the_client_connection(single_driver):
    # when
    outcome = await cancel_during_sleep(single_driver)
    # then: the driver recovered the connection (cancel + rollback) and kept it in the pool: the
    # next borrow gets the same, still open client connection
    assert outcome.client_kept is True
    assert outcome.before == outcome.after == PoolStats(in_use=0, idle=1, waiting=0)


@PGBOUNCER_SESSION_ONLY
async def test_session_mode_cancel_in_autocommit_keeps_the_backend(single_driver):
    # when
    outcome = await cancel_during_sleep(single_driver)
    # then: the kept client connection still owns its server connection
    assert outcome.pid_after == outcome.pid_before


async def test_cancel_leaves_another_clients_statement_alone(readonly_db):
    # when
    outcome = await cancel_beside_another_client()
    # then
    assert outcome == CancelBeside(cancelled=True, statement_stopped=True, other_outcome="ok")


async def test_cancel_inside_a_transaction_closes_the_client_connection(scratch):
    # when
    outcome = await cancel_in_transaction(scratch)
    # then: the client side of ADR-0003 Decision 7 holds through the proxy
    assert (outcome.cancelled, outcome.connection_closed) == (True, True)


async def test_cancel_inside_a_transaction_loses_the_write(scratch):
    # when
    outcome = await cancel_in_transaction(scratch)
    # then
    assert outcome.rows_left == 0


async def test_after_a_cancel_inside_a_transaction_the_next_borrow_is_usable_and_idle(scratch):
    # when
    outcome = await cancel_in_transaction(scratch)
    # then
    assert (outcome.next_rows, outcome.next_in_transaction) == ([(1,)], False)


async def test_cancel_inside_a_transaction_stops_the_statement_and_ends_the_backend(scratch):
    # when
    outcome = await cancel_in_transaction(scratch)
    # then: the server connection left inside a failed transaction is not reused
    assert (outcome.statement_stopped, outcome.backend_ended) == (True, True)
    assert outcome.next_reuses_server is False


async def test_a_cancelled_commit_closes_the_client_connection_and_loses_the_row(
    slow_commit_table,
):
    # when
    outcome = await discard_aftermath("commit", table=slow_commit_table)
    # then
    assert (outcome.cancelled, outcome.client_closed, outcome.rows_left) == (True, True, 0)


async def test_a_cancelled_commit_keeps_its_backend_for_the_next_client(slow_commit_table):
    # when
    outcome = await discard_aftermath("commit", table=slow_commit_table)
    # then: the driver discards the client connection, but the backend (its transaction ended
    # with the failed COMMIT) goes back to PgBouncer's pool and the next client gets it
    assert (outcome.backend_ended, outcome.next_gets_the_backend) == (False, True)


async def test_a_client_discarded_inside_a_transaction_ends_its_backend(readonly_db):
    # when: cancelled while holding an open stream inside a transaction
    outcome = await discard_aftermath("stream-in-transaction")
    # then
    assert outcome == DiscardAftermath(
        cancelled=True,
        client_closed=True,
        backend_ended=True,
        next_gets_the_backend=False,
        rows_left=None,
    )


async def test_a_backend_lost_inside_a_transaction_fails_the_next_statement_as_a_disconnect(
    async_env,
):
    # when: the pin's transaction ran a statement on that backend, which is then terminated
    outcome = await terminate_inside_a_transaction("statement")
    # then: as on a direct connection - the server's FATAL, a disconnect, the connection discarded
    assert outcome.terminated is True
    assert type(outcome.error) is OperationalError
    assert (outcome.message, outcome.is_disconnect) == (ADMIN_SHUTDOWN, True)
    assert outcome.client_closed is True


async def test_a_backend_lost_inside_a_transaction_marks_the_pin_broken_at_the_next_statement(
    async_env,
):
    # when
    outcome = await terminate_inside_a_transaction("statement")
    # then
    assert outcome.broken is True


async def test_a_backend_lost_inside_a_transaction_fails_commit_as_internal_error(async_env):
    # when
    outcome = await terminate_inside_a_transaction("commit")
    # then: unlike a direct connection (OperationalError, a disconnect), psycopg reads two results
    # for the COMMIT; Django's InternalError, not a disconnect: the driver discards the connection
    assert outcome.terminated is True
    assert type(outcome.error) is InternalError
    assert (outcome.message, outcome.is_disconnect) == (TWO_RESULTS_FOR_COMMIT, False)
    assert outcome.client_closed is True


async def test_a_backend_lost_inside_a_transaction_does_not_mark_the_pin_broken_at_commit(
    async_env,
):
    # when
    outcome = await terminate_inside_a_transaction("commit")
    # then: the InternalError is not a disconnect (ADR-0001 6c)
    assert outcome.broken is False


@pytest.mark.parametrize("then", ["statement", "commit"])
async def test_a_pin_whose_backend_was_lost_inside_a_transaction_leaves_cleanly(async_env, then):
    # when
    outcome = await terminate_inside_a_transaction(then)
    # then: rollback and the pin exit raise nothing; nothing stays in flight or in use
    assert (outcome.rollback_error, outcome.exit_error) == (None, None)
    assert (outcome.in_flight, outcome.pool_in_use, outcome.pool_waiting) == (0, 0, 0)


# --------------------------------------------------------------------------- session mode
@PGBOUNCER_SESSION_ONLY
async def test_session_mode_a_discarded_idle_client_keeps_its_backend_for_the_next_client(
    readonly_db,
):
    # when: cancelled while holding an open autocommit stream (a held cursor; nothing in flight)
    outcome = await discard_aftermath("stream-in-autocommit")
    # then: PgBouncer resets the backend (DISCARD ALL) and hands it to the next client, which
    # sees neither the held cursor nor the setting the discarded client left there
    assert outcome == DiscardAftermath(
        cancelled=True,
        client_closed=True,
        backend_ended=False,
        next_gets_the_backend=True,
        rows_left=None,
        next_cursors=0,
        next_setting=RESET_SETTING,
    )


@PGBOUNCER_SESSION_ONLY
async def test_session_mode_a_cancelled_cursor_close_keeps_its_backend_for_the_next_client(
    readonly_db,
):
    # when: cancelled while leaving an autocommit stream, its cursor CLOSE in flight (client side)
    outcome = await discard_aftermath("cursor-close")
    # then: the same as any idle client with a held cursor
    assert outcome == DiscardAftermath(
        cancelled=True,
        client_closed=True,
        backend_ended=False,
        next_gets_the_backend=True,
        rows_left=None,
        next_cursors=0,
        next_setting=RESET_SETTING,
    )


@PGBOUNCER_SESSION_ONLY
async def test_session_mode_a_stale_cancel_hits_nobody(readonly_db):
    # when
    outcome = await stale_cancel()
    # then: the idle sender still owns its server connection, so the victim is elsewhere
    assert outcome == StaleCancel(
        victim_shares_server=False, victim_outcome="ok", victim_slept_fully=True
    )


@PGBOUNCER_SESSION_ONLY
async def test_session_mode_a_terminated_backend_fails_the_next_transaction_as_internal_error(
    readonly_db,
):
    # when
    outcome = await terminate_then_transaction()
    # then: PgBouncer forwards the server's FATAL while the client is idle; psycopg then reads two
    # results for the lazy BEGIN. The driver raises Django's InternalError (ADR-0003's
    # normalization) and discards the connection, but the error is not a disconnect.
    assert outcome.terminated is True
    assert type(outcome.error) is InternalError
    assert (outcome.message, outcome.is_disconnect) == (TWO_RESULTS_FOR_BEGIN, False)
    assert outcome.connection_closed is True


@PGBOUNCER_SESSION_ONLY
async def test_session_mode_after_a_lost_idle_backend_the_next_statement_is_a_disconnect(
    readonly_db,
):
    # when
    outcome = await terminate_then_transaction()
    # then
    assert type(outcome.next_error) is OperationalError
    assert outcome.next_is_disconnect is True


@PGBOUNCER_SESSION_ONLY
async def test_session_mode_a_terminated_pinned_backend_does_not_mark_the_pin_broken(async_env):
    # when: the pin's backend is terminated after begin() (BEGIN is still unsent)
    outcome = await terminate_pinned_backend()
    # then: the first statement raises InternalError, which is not a disconnect, so the pin is
    # not marked broken (ADR-0001 6c); rollback and the pin exit still raise nothing
    assert outcome.terminated is True
    assert isinstance(outcome.next_error, InternalError)
    assert outcome.broken is False
    assert (outcome.rollback_error, outcome.exit_error, outcome.in_flight) == (None, None, 0)


@PGBOUNCER_SESSION_ONLY
async def test_session_mode_the_statement_after_a_lost_pin_backend_marks_the_pin_broken(async_env):
    # when
    outcome = await terminate_pinned_backend(second_statement=True)
    # then: the second statement's error is a disconnect (the driver had discarded the
    # connection), and only that marks the pin broken
    assert isinstance(outcome.second_error, OperationalError)
    assert outcome.broken_after_second is True


# --------------------------------------------------------------------------- transaction mode
@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_a_stale_cancel_does_not_reach_the_next_client(readonly_db):
    # when
    outcome = await stale_cancel()
    # then: the victim runs on the sender's former server connection and is not cancelled
    assert outcome == StaleCancel(
        victim_shares_server=True, victim_outcome="ok", victim_slept_fully=True
    )


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_a_terminated_idle_backend_does_not_reach_the_client(readonly_db):
    # when
    outcome = await terminate_then_transaction()
    # then
    assert outcome.terminated is True
    assert (outcome.error, outcome.next_error, outcome.connection_closed) == (None, None, False)


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_a_terminated_idle_pin_backend_does_not_reach_the_pin(async_env):
    # when: the backend the pin used before begin() is terminated (BEGIN is still unsent)
    outcome = await terminate_pinned_backend(second_statement=True)
    # then: the pin's transaction starts on another server connection
    assert outcome.terminated is True
    assert (outcome.next_error, outcome.broken) == (None, False)
    assert (outcome.second_error, outcome.broken_after_second) == (None, False)


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_a_pin_whose_idle_backend_was_terminated_leaves_cleanly(
    async_env,
):
    # when
    outcome = await terminate_pinned_backend(second_statement=True)
    # then: rollback and the pin exit raise nothing, nothing stays in flight or in use
    assert (outcome.rollback_error, outcome.exit_error) == (None, None)
    assert (outcome.in_flight, outcome.pool.in_use, outcome.pool.waiting) == (0, 0, 0)

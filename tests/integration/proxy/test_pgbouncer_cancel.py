"""Cancellation and lost backends behind PgBouncer (issue #89; ADR-0001 6b/6c, ADR-0003 D7).

The client side of the cancel contract is what the driver controls; the server side (does the
statement stop, does the backend end, who gets it next) is what the proxy changes.
"""

from django.db import InternalError, OperationalError

from asyncopation.drivers.base import PoolStats
from tests.support.backends import (
    PGBOUNCER_SESSION_ONLY,
    PGBOUNCER_TRANSACTION_ONLY,
    PROXY_ONLY,
)
from tests.support.drivers import cancel_during_sleep
from tests.support.executors.postgres import terminate_pinned_backend
from tests.support.proxy import (
    BackendLoss,
    CancelBeside,
    CancelInTransaction,
    DiscardAftermath,
    StaleCancel,
    cancel_beside_another_client,
    cancel_in_transaction,
    discard_aftermath,
    stale_cancel,
    terminate_then_transaction,
)

pytestmark = PROXY_ONLY


# --------------------------------------------------------------------------- both modes
async def test_cancel_in_autocommit_stops_the_statement_on_the_server(single_driver):
    # when
    outcome = await cancel_during_sleep(single_driver)
    # then: psycopg's cancel request reaches the backend running the statement
    assert outcome.cancelled is True
    assert outcome.statement_stopped is True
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


async def test_cancel_inside_a_transaction_stops_the_statement_and_ends_the_backend(scratch):
    # when
    outcome = await cancel_in_transaction(scratch)
    # then: ADR-0003 Decision 7 holds through the proxy; the server connection left inside a
    # failed transaction is not reused
    assert outcome == CancelInTransaction(
        cancelled=True,
        connection_closed=True,
        statement_stopped=True,
        backend_ended=True,
        next_reuses_server=False,
        next_in_transaction=False,
        next_rows=[(1,)],
        rows_left=0,
    )


async def test_a_cancelled_commit_keeps_its_backend_for_the_next_client(slow_commit_table):
    # when
    outcome = await discard_aftermath("commit", table=slow_commit_table)
    # then: the driver discards the client connection, but the backend (its transaction ended
    # with the failed COMMIT) goes back to PgBouncer's pool and the next client gets it; the row
    # was not committed
    assert outcome == DiscardAftermath(
        cancelled=True,
        client_closed=True,
        backend_ended=False,
        next_gets_the_backend=True,
        rows_left=0,
    )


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


# --------------------------------------------------------------------------- session mode
@PGBOUNCER_SESSION_ONLY
async def test_session_mode_a_discarded_idle_client_keeps_its_backend_for_the_next_client(
    readonly_db,
):
    # when: cancelled while holding an open autocommit stream (a held cursor; nothing in flight)
    outcome = await discard_aftermath("stream-in-autocommit")
    # then: PgBouncer resets the backend (DISCARD ALL) and hands it to the next client
    assert outcome == DiscardAftermath(
        cancelled=True,
        client_closed=True,
        backend_ended=False,
        next_gets_the_backend=True,
        rows_left=None,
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
    # results for the lazy BEGIN. The driver discards the connection, but the error is not a
    # disconnect (is_disconnect); the next statement's error is.
    assert outcome == BackendLoss(
        terminated=True,
        error=InternalError.__name__,
        is_disconnect=False,
        connection_closed=True,
        next_outcome=OperationalError.__name__,
    )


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
    assert outcome == BackendLoss(
        terminated=True, error="ok", is_disconnect=False, connection_closed=False, next_outcome="ok"
    )


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_a_terminated_idle_pin_backend_does_not_reach_the_pin(async_env):
    # when: the backend the pin used before begin() is terminated (BEGIN is still unsent)
    outcome = await terminate_pinned_backend()
    # then: the pin's transaction starts on another server connection
    assert outcome.terminated is True
    assert (outcome.next_error, outcome.broken) == (None, False)
    assert (outcome.rollback_error, outcome.exit_error, outcome.in_flight) == (None, None, 0)

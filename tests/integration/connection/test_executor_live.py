"""Executors against a real server (PostgreSQL, MySQL, MariaDB): concurrency, pinning, owner rule,
broken transactions, streams and cancellation while waiting for a pooled connection (ADR-0001
Validation; MySQL/MariaDB since #7b)."""

import pytest
from django.db import DatabaseError, InterfaceError, OperationalError
from django.db.transaction import TransactionManagementError

from asyncopation import ConcurrentQueryError
from asyncopation.drivers.base import PoolStats
from tests.support.backends import (
    BACKEND_TERMINATION_DIRECT_ONLY,
    CLIENT_BOUND_TO_BACKEND,
    CLIENT_OWNS_BACKEND,
    NO_SERVER_SIDE_CANCEL_ONLY,
    NOT_ON_ORACLE,
    ORACLE_ONLY,
    PGBOUNCER_TRANSACTION_ONLY,
    SERVER_SIDE_CANCEL_ONLY,
)
from tests.support.executors.live import (
    break_out_of_a_pinned_stream,
    cancel_a_pin_waiting_for_a_connection,
    cancel_pin_mid_statement,
    cancel_racing_the_release,
    cancel_while_waiting_for_a_connection,
    child_queries_inside_transaction,
    close_and_count_proxy_clients,
    close_and_count_sessions,
    close_while_a_transaction_is_pinned,
    configured_spy_registry,
    create_task_child_after_exit,
    deadline_inside_transaction,
    deadline_outside_transaction,
    gather_sleeping_queries,
    leave_pin_with_open_stream,
    observe_gathered_queries_on_the_server,
    pinned_backends,
    pinned_clients,
    proxy_clients_after_settling,
    savepoint_from_taskgroup_child,
    terminate_pinned_backend,
)

CHILDREN = pytest.mark.parametrize("taskgroup", [False, True], ids=["gather", "taskgroup"])
# Race probes, not exact interleavings: the delays only make a given order likely. What every
# case asserts holds for any order (nothing leaks), so a different interleaving still passes.
RACES = pytest.mark.parametrize(
    ("delay", "cancel_first"),
    [
        pytest.param(0, True, id="cancel-then-release"),
        pytest.param(0, False, id="release-then-cancel-same-tick"),
        pytest.param(0.0005, False, id="cancel-0.5ms-after-release"),
        pytest.param(0.002, False, id="cancel-2ms-after-release"),
        pytest.param(0.01, False, id="cancel-10ms-after-release"),
    ],
)


# Slow scenarios (seconds on MySQL/MariaDB) run once per module; their tests assert on the outcome.
@pytest.fixture(scope="module")
async def broken_pin(lifecycle_configured, seeded_db, django_db_blocker):
    with django_db_blocker.unblock():
        async with configured_spy_registry():
            return await deadline_inside_transaction()


@pytest.fixture(scope="module")
async def broken_stream_pin(lifecycle_configured, seeded_db, django_db_blocker):
    with django_db_blocker.unblock():
        async with configured_spy_registry():
            return await deadline_inside_transaction(stream=True)


@pytest.fixture(scope="module")
async def close_gave_up(lifecycle_configured, seeded_db, django_db_blocker):
    with django_db_blocker.unblock():
        async with configured_spy_registry() as sessions:
            return await close_while_a_transaction_is_pinned(0.3, sessions)


# --------------------------------------------------------------------------- borrowed
async def test_gathered_queries_run_on_separate_backends(spy):
    # when
    outcome = await gather_sleeping_queries(4, 0.5)
    # then
    assert outcome.backends == 4


async def test_gathered_queries_overlap_on_the_server(spy):
    # when
    outcome = await observe_gathered_queries_on_the_server(3)
    # then
    assert outcome.active_on_server == 3


async def test_gathered_queries_cancelled_while_overlapping_leak_nothing(spy):
    # when
    outcome = await observe_gathered_queries_on_the_server(3)
    # then
    assert outcome.all_cancelled is True
    assert (outcome.in_flight, outcome.pool.in_use, outcome.pool.waiting) == (0, 0, 0)


@CLIENT_BOUND_TO_BACKEND
async def test_gathered_queries_leave_nothing_on_the_server_after_close(spy, sessions):
    # given
    await gather_sleeping_queries(3, 0.2)
    # when
    error, left = await close_and_count_sessions(sessions)
    # then
    assert (error, left) == (None, 0)


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_gathered_queries_leave_no_proxy_client_after_close(spy, app_name):
    # given
    await gather_sleeping_queries(3, 0.2)
    # when
    outcome = await close_and_count_proxy_clients(app_name)
    # then: behind a transaction pooler the client connections are ours, the servers the proxy's
    assert outcome.close_error is None
    assert outcome.before_close >= 1
    assert outcome.after_close == 0


# --------------------------------------------------------------------------- pinned
async def test_a_pin_keeps_one_client_connection_for_all_its_statements(spy):
    # when
    same = await pinned_clients(4)
    # then
    assert same is True


@CLIENT_BOUND_TO_BACKEND
async def test_a_pin_reuses_one_backend_for_all_its_statements(spy):
    # when
    pids = await pinned_backends(4)
    # then
    assert len(set(pids)) == 1


async def test_cancelling_the_owner_mid_statement_cancels_the_pin_task(spy):
    # when
    outcome = await cancel_pin_mid_statement()
    # then
    assert outcome.cancelled is True


async def test_cancelling_the_owner_mid_statement_releases_the_connection_and_the_unit(spy):
    # when
    outcome = await cancel_pin_mid_statement()
    # then
    assert outcome.in_flight == 0
    assert (outcome.pool.in_use, outcome.pool.waiting) == (0, 0)


async def test_cancelling_an_autocommit_pin_does_not_break_it(spy):
    # when
    outcome = await cancel_pin_mid_statement()
    # then
    assert outcome.broken is False


@CLIENT_BOUND_TO_BACKEND
async def test_cancelling_the_owner_leaves_no_session_behind_after_close(spy, sessions):
    # given
    await cancel_pin_mid_statement()
    # when
    error, left = await close_and_count_sessions(sessions)
    # then: on MySQL / MariaDB the cancel already discarded the connection, so what this shows
    # there is that the server ended the cancelled session (ADR-0003 Decision 7)
    assert (error, left) == (None, 0)


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_cancelling_the_owner_leaves_no_proxy_client_after_close(
    spy, app_name
):
    # given
    await cancel_pin_mid_statement()
    # when
    outcome = await close_and_count_proxy_clients(app_name)
    # then
    assert outcome.close_error is None
    assert outcome.before_close >= 1
    assert outcome.after_close == 0


# --------------------------------------------------------------------------- owner rule
@CHILDREN
async def test_a_child_querying_inside_a_transaction_raises_concurrent_query_error(spy, taskgroup):
    # when
    outcome = await child_queries_inside_transaction(taskgroup=taskgroup)
    # then
    assert isinstance(outcome.error, ConcurrentQueryError)


@CHILDREN
async def test_the_refused_child_leaves_the_owners_transaction_open_and_healthy(spy, taskgroup):
    # when
    outcome = await child_queries_inside_transaction(taskgroup=taskgroup)
    # then
    assert (outcome.in_transaction_before, outcome.broken) == (True, False)


@CHILDREN
async def test_the_owners_transaction_still_rolls_back_cleanly(spy, taskgroup):
    # when
    outcome = await child_queries_inside_transaction(taskgroup=taskgroup)
    # then
    assert (outcome.rollback_error, outcome.in_transaction_after) == (None, False)


@CHILDREN
async def test_the_owners_pin_keeps_its_client_connection_through_the_children(spy, taskgroup):
    # when
    outcome = await child_queries_inside_transaction(taskgroup=taskgroup)
    # then
    assert outcome.client_stable is True


@CHILDREN
@CLIENT_BOUND_TO_BACKEND
async def test_the_owners_pin_keeps_its_backend_through_the_children(spy, taskgroup):
    # when
    outcome = await child_queries_inside_transaction(taskgroup=taskgroup)
    # then
    assert outcome.pid_stable is True


async def test_a_savepoint_opened_from_a_taskgroup_child_raises(spy):
    # when
    error = await savepoint_from_taskgroup_child()
    # then
    assert isinstance(error, ConcurrentQueryError)


async def test_a_create_task_child_querying_after_the_block_exited_raises(spy):
    # when
    error = await create_task_child_after_exit()
    # then
    assert isinstance(error, ConcurrentQueryError)


@CLIENT_BOUND_TO_BACKEND
async def test_a_refused_use_after_the_block_takes_no_connection_from_the_pool(spy, sessions):
    # given
    await create_task_child_after_exit()
    # when
    error, left = await close_and_count_sessions(sessions)
    # then
    assert (error, left) == (None, 0)


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_a_refused_use_after_the_block_leaves_no_proxy_client(spy, app_name):
    # given
    await create_task_child_after_exit()
    # when
    outcome = await close_and_count_proxy_clients(app_name)
    # then
    assert outcome.close_error is None
    assert outcome.before_close >= 1
    assert outcome.after_close == 0


# --------------------------------------------------------------------------- broken transaction
async def test_a_statement_cancelled_in_a_transaction_marks_the_pin_broken(broken_pin):
    # when: the scenario ran once for the module (the `broken_pin` fixture)
    outcome = broken_pin
    # then
    assert (outcome.timed_out, outcome.broken) == (True, True)


async def test_the_next_statement_of_a_broken_pin_raises_transaction_management_error(broken_pin):
    # when: the scenario ran once for the module (the `broken_pin` fixture)
    outcome = broken_pin
    # then
    assert isinstance(outcome.next_error, TransactionManagementError)


async def test_rollback_on_the_broken_pin_is_a_no_op(broken_pin):
    # when: the scenario ran once for the module (the `broken_pin` fixture)
    outcome = broken_pin
    # then
    assert outcome.rollback_error is None


async def test_leaving_the_broken_pin_discards_the_connection(broken_pin):
    # when: the scenario ran once for the module (the `broken_pin` fixture)
    outcome = broken_pin
    # then
    assert outcome.backend_ended is True


async def test_the_pool_settles_after_the_broken_pin_was_left(broken_pin):
    # when: the scenario ran once for the module (the `broken_pin` fixture)
    outcome = broken_pin
    # then
    assert (outcome.pool.in_use, outcome.pool.waiting, outcome.in_flight) == (0, 0, 0)


@SERVER_SIDE_CANCEL_ONLY
async def test_a_statement_cancelled_without_a_transaction_does_not_break_the_pin(spy):
    # when
    outcome = await deadline_outside_transaction()
    # then
    assert (outcome.timed_out, outcome.next_error, outcome.broken) == (True, None, False)


@NO_SERVER_SIDE_CANCEL_ONLY
async def test_a_statement_cancelled_without_a_transaction_closes_the_pinned_connection(spy):
    # when
    outcome = await deadline_outside_transaction()
    # then: asyncmy closed the pinned connection (ADR-0001 Decision 6c, a documented limit); the
    # executor is not broken, the next statement fails on the closed connection
    assert (outcome.timed_out, outcome.broken) == (True, False)
    assert isinstance(outcome.next_error, InterfaceError)


async def test_a_stream_read_cancelled_in_a_transaction_marks_the_pin_broken(broken_stream_pin):
    # when: the scenario ran once for the module (the `broken_stream_pin` fixture)
    outcome = broken_stream_pin
    # then
    assert (outcome.timed_out, outcome.broken) == (True, True)


async def test_the_next_statement_after_a_cancelled_stream_read_is_refused(broken_stream_pin):
    # when: the scenario ran once for the module (the `broken_stream_pin` fixture)
    outcome = broken_stream_pin
    # then
    assert isinstance(outcome.next_error, TransactionManagementError)


async def test_leaving_the_pin_after_a_cancelled_stream_read_discards_the_connection(
    broken_stream_pin,
):
    # when: the scenario ran once for the module (the `broken_stream_pin` fixture)
    outcome = broken_stream_pin
    # then
    assert outcome.backend_ended is True


async def test_the_pool_settles_after_a_cancelled_stream_read(broken_stream_pin):
    # when: the scenario ran once for the module (the `broken_stream_pin` fixture)
    outcome = broken_stream_pin
    # then
    assert (outcome.pool.in_use, outcome.pool.waiting, outcome.in_flight) == (0, 0, 0)


@BACKEND_TERMINATION_DIRECT_ONLY
@pytest.mark.parametrize(
    "error_type",
    [
        pytest.param(OperationalError, marks=NOT_ON_ORACLE, id="operational"),
        # python-oracledb has no class of its own for a lost connection
        pytest.param(DatabaseError, marks=ORACLE_ONLY, id="oracle"),
    ],
)
async def test_a_terminated_backend_surfaces_as_django_s_error(spy, error_type):
    # when
    outcome = await terminate_pinned_backend()
    # then
    assert outcome.terminated is True
    assert type(outcome.next_error) is error_type


@BACKEND_TERMINATION_DIRECT_ONLY
async def test_a_terminated_backend_marks_the_pin_broken(spy):
    # when
    outcome = await terminate_pinned_backend()
    # then
    assert outcome.broken is True


@CLIENT_BOUND_TO_BACKEND
async def test_rollback_and_the_pin_exit_after_a_terminated_backend_raise_nothing(spy):
    # when
    outcome = await terminate_pinned_backend()
    # then
    assert (outcome.rollback_error, outcome.exit_error) == (None, None)


@CLIENT_BOUND_TO_BACKEND
async def test_the_pool_replaces_a_terminated_backend_and_nothing_stays_in_flight(spy):
    # when
    outcome = await terminate_pinned_backend()
    # then
    assert (outcome.pool.in_use, outcome.pool.waiting, outcome.in_flight) == (0, 0, 0)


async def test_close_gives_up_on_an_open_pin_transaction_with_a_timeout_error(close_gave_up):
    # when: the scenario ran once for the module (the `close_gave_up` fixture)
    outcome = close_gave_up
    # then
    assert isinstance(outcome.close_error, TimeoutError)


async def test_a_statement_on_a_pin_close_gave_up_on_raises_concurrent_query_error(close_gave_up):
    # when: the scenario ran once for the module (the `close_gave_up` fixture)
    outcome = close_gave_up
    # then
    assert isinstance(outcome.statement_error, ConcurrentQueryError)
    assert "drivers were closed by close()" in str(outcome.statement_error)


async def test_leaving_a_pin_after_close_gave_up_raises_nothing(close_gave_up):
    # when: the scenario ran once for the module (the `close_gave_up` fixture)
    outcome = close_gave_up
    # then
    assert outcome.exit_error is None
    assert outcome.in_flight == 0


@CLIENT_OWNS_BACKEND
async def test_leaving_a_pin_after_close_gave_up_ends_the_backend(close_gave_up):
    # when: the scenario ran once for the module (the `close_gave_up` fixture)
    outcome = close_gave_up
    # then: after begin() alone psycopg has not sent BEGIN (behind a pooler: not this backend's)
    assert outcome.backend_ended is True


@CLIENT_BOUND_TO_BACKEND
async def test_no_session_is_left_after_leaving_a_pin_close_gave_up_on(close_gave_up):
    # when: the scenario ran once for the module (the `close_gave_up` fixture)
    outcome = close_gave_up
    # then
    assert outcome.sessions == 0


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_no_proxy_client_is_left_after_leaving_a_pin_close_gave_up_on(
    spy, sessions, app_name
):
    # given
    outcome = await close_while_a_transaction_is_pinned(0.3, sessions, count_proxy_clients=True)
    # when
    clients = await proxy_clients_after_settling(app_name)
    # then: the tag reached PgBouncer while the pin was open, so 0 after is not vacuous
    assert outcome.proxy_clients_before_close >= 1
    assert clients == 0


# --------------------------------------------------------------------------- streams
async def test_leaving_a_stream_midway_inside_a_transaction_leaks_nothing(spy):
    # when
    outcome = await break_out_of_a_pinned_stream()
    # then
    assert outcome.first_chunk == [(1,), (2,)]
    assert outcome.in_flight == 0
    assert (outcome.pool.in_use, outcome.pool.waiting) == (0, 0)


async def test_reading_a_stream_after_its_block_ended_raises(spy):
    # when
    outcome = await break_out_of_a_pinned_stream()
    # then
    assert isinstance(outcome.read_after_block, ConcurrentQueryError)


async def test_reading_a_stream_after_the_pin_ended_raises(spy):
    # when
    outcome = await break_out_of_a_pinned_stream()
    # then
    assert isinstance(outcome.read_after_pin, ConcurrentQueryError)


async def test_leaving_the_pin_with_an_open_stream_closes_it_and_leaks_nothing(spy):
    # when
    read_error, in_flight, pool = await leave_pin_with_open_stream()
    # then
    assert isinstance(read_error, ConcurrentQueryError)
    assert in_flight == 0
    assert pool.in_use == 0


@CLIENT_BOUND_TO_BACKEND
async def test_a_stream_left_open_at_pin_exit_leaves_no_session_after_close(spy, sessions):
    # given
    await leave_pin_with_open_stream()
    # when
    error, left = await close_and_count_sessions(sessions)
    # then
    assert (error, left) == (None, 0)


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_a_stream_left_open_at_pin_exit_leaves_no_proxy_client(
    spy, app_name
):
    # given
    await leave_pin_with_open_stream()
    # when
    outcome = await close_and_count_proxy_clients(app_name)
    # then
    assert outcome.close_error is None
    assert outcome.before_close >= 1
    assert outcome.after_close == 0


# --------------------------------------------------------------------------- pool waiters
async def test_cancelling_a_borrower_waiting_for_a_connection_cancels_its_task(tight_spy):
    # when
    outcome = await cancel_while_waiting_for_a_connection()
    # then
    assert outcome.cancelled is True


async def test_a_cancelled_waiting_borrower_stops_counting_as_in_flight(tight_spy):
    # when
    outcome = await cancel_while_waiting_for_a_connection()
    # then
    assert outcome.in_flight_after_cancel == 1  # only the stream that holds the connection
    assert outcome.in_flight == 0


async def test_a_cancelled_waiting_borrower_leaks_no_connection(tight_spy):
    # when
    outcome = await cancel_while_waiting_for_a_connection()
    # then
    assert outcome.pool == PoolStats(in_use=0, idle=1, waiting=0)
    assert outcome.fresh_rows == [(1,)]


async def test_a_pin_cancelled_while_waiting_for_a_connection_is_cancelled(tight_spy):
    # when
    outcome = await cancel_a_pin_waiting_for_a_connection()
    # then
    assert outcome.cancelled is True


async def test_a_cancelled_waiting_pin_stops_counting_as_in_flight(tight_spy):
    # when
    outcome = await cancel_a_pin_waiting_for_a_connection()
    # then
    assert outcome.in_flight_after_cancel == 1  # only the stream that holds the connection
    assert outcome.in_flight == 0


async def test_a_cancelled_waiting_pin_leaks_no_connection(tight_spy):
    # when
    outcome = await cancel_a_pin_waiting_for_a_connection()
    # then
    assert outcome.pool == PoolStats(in_use=0, idle=1, waiting=0)
    assert outcome.fresh_rows == [(1,)]


@RACES
async def test_a_cancel_racing_the_acquisition_returns_the_connection(
    tight_spy, delay, cancel_first
):
    # when
    outcome = await cancel_racing_the_release(delay, cancel_first=cancel_first)
    # then
    assert outcome.pool.in_use == 0
    assert outcome.fresh_rows == [(1,)]


@RACES
async def test_a_cancel_racing_the_acquisition_leaves_nothing_in_flight(
    tight_spy, delay, cancel_first
):
    # when
    outcome = await cancel_racing_the_release(delay, cancel_first=cancel_first)
    # then
    assert (outcome.in_flight, outcome.pool.waiting) == (0, 0)

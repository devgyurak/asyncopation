"""How the driver's client pool maps onto PgBouncer's server pool (issue #89, input for #8).

`pool_mapping`: `SHOW POOLS` deltas for a driver with 4 client connections, idle and while 3 of
them hold a transaction (on a database created for the run, so no other client shares the pool).
"""

from tests.support.backends import (
    PGBOUNCER_ONLY,
    PGBOUNCER_SESSION_ONLY,
    PGBOUNCER_TRANSACTION_ONLY,
)
from tests.support.proxy import (
    clients_left_after_close,
    measurement_lock_is_free,
    pool_mapping,
    second_run_outcome,
)

pytestmark = PGBOUNCER_ONLY


@PGBOUNCER_SESSION_ONLY
async def test_session_mode_every_client_connection_holds_a_server_connection(readonly_db):
    # when
    outcome = await pool_mapping(clients=4, busy=3)
    # then: idle client connections hold their server connections too
    assert (outcome.idle["cl_active"], outcome.idle["sv_active"]) == (4, 4)
    assert (outcome.busy["cl_active"], outcome.busy["sv_active"]) == (4, 4)


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_only_open_transactions_hold_server_connections(readonly_db):
    # when
    outcome = await pool_mapping(clients=4, busy=3)
    # then
    assert (outcome.idle["cl_active"], outcome.idle["sv_active"]) == (4, 0)
    assert (outcome.busy["cl_active"], outcome.busy["sv_active"]) == (4, 3)


async def test_closing_the_driver_leaves_no_client_connection_on_the_proxy(readonly_db):
    # when
    while_open, after_close = await clients_left_after_close()
    # then: PgBouncer's view of a client-side leak (server sessions are its own behind a proxy)
    assert (while_open, after_close) == (3, 0)


async def test_a_second_run_cannot_take_the_measurement_lock(readonly_db):
    # when: this run holds the lock (tests/integration/conftest.py); another connection tries
    free = await measurement_lock_is_free()
    # then: a second run - whatever its test database - stops before its first test
    assert free is False


def test_a_second_run_through_the_proxy_stops_before_its_first_test(readonly_db):
    # when: another pytest run through the same proxy starts while this one holds the lock
    returncode, output = second_run_outcome()
    # then
    assert returncode == 1
    assert "another run is using the proxy services" in output
    assert "no tests ran" in output

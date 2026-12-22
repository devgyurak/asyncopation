"""Prepared statements behind PgBouncer (issue #89): psycopg `prepare_threshold` with client- and
server-side binding, with PgBouncer's prepared-statement tracking on (`max_prepared_statements =
200`, the configured value) and off (0).

`prepared_after_hop`: the driver runs a statement (and a follow-up), another client holds that
server connection, an impostor prepares a different statement under the same psycopg name
(`_pg3_0`) elsewhere, and the driver runs both statements again.
"""

import pytest

from tests.support.backends import (
    PGBOUNCER_ONLY,
    PGBOUNCER_SESSION_ONLY,
    PGBOUNCER_TRANSACTION_ONLY,
)
from tests.support.drivers import TzCase
from tests.support.proxy import PreparedHop, prepared_after_hop

pytestmark = PGBOUNCER_ONLY

CLIENT_DEFAULT = {"prepare_threshold": None}  # Django's default (and the driver's)
CLIENT_PREPARE = {"prepare_threshold": 0}
SERVER_DEFAULT = {"server_side_binding": True, "prepare_threshold": None}
SERVER_PREPARE = {"server_side_binding": True, "prepare_threshold": 0}
# USE_TZ off with the server's own zone: the driver runs no set-up statement of its own, so the
# first statement it prepares is the test's (with set-up, see the open failure below).
NO_SETUP = TzCase(False, None, "Etc/UTC")
CORRECT_MOVED = PreparedHop("correct", "correct", "correct", moved=True)


@pytest.mark.parametrize("max_prepared", [0, 200], ids=["untracked", "tracked"])
@pytest.mark.parametrize(
    "options",
    [
        pytest.param(CLIENT_DEFAULT, id="client-binding"),
        pytest.param(CLIENT_PREPARE, id="client-binding-threshold-0"),
        pytest.param(SERVER_DEFAULT, id="server-binding"),
        pytest.param(SERVER_PREPARE, id="server-binding-threshold-0"),
    ],
)
@PGBOUNCER_SESSION_ONLY
async def test_session_mode_prepared_statements_stay_on_the_clients_server(
    readonly_db, options, max_prepared
):
    # when
    outcome = await prepared_after_hop(options=options, max_prepared=max_prepared)
    # then: the holder cannot take a session-pooled client's server connection
    assert outcome == PreparedHop("correct", "correct", "correct", moved=False)


@PGBOUNCER_SESSION_ONLY
async def test_session_mode_untracked_named_statements_without_set_up_stay_correct(readonly_db):
    # when: the case transaction mode gets wrong (see below)
    outcome = await prepared_after_hop(options=SERVER_PREPARE, max_prepared=0, case=NO_SETUP)
    # then
    assert outcome == PreparedHop("correct", "correct", "correct", moved=False)


@pytest.mark.parametrize(
    ("options", "max_prepared"),
    [
        pytest.param(CLIENT_DEFAULT, 0, id="client-binding-untracked"),
        pytest.param(CLIENT_PREPARE, 0, id="client-binding-threshold-0-untracked"),
        pytest.param(SERVER_DEFAULT, 0, id="server-binding-untracked"),
        pytest.param(SERVER_PREPARE, 200, id="server-binding-threshold-0-tracked"),
    ],
)
@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_statements_survive_a_server_hop(readonly_db, options, max_prepared):
    # when
    outcome = await prepared_after_hop(options=options, max_prepared=max_prepared)
    # then: client-side binding never prepares, prepare_threshold=None only uses unnamed
    # statements, and PgBouncer's tracking re-prepares named ones on the new server connection
    assert outcome == CORRECT_MOVED


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_untracked_named_statements_run_another_clients_statement(
    readonly_db,
):
    # when
    outcome = await prepared_after_hop(options=SERVER_PREPARE, max_prepared=0, case=NO_SETUP)
    # then: silently wrong - the driver's `_pg3_0` runs the impostor's statement (value * 1000);
    # its follow-up `_pg3_1` does not exist on that server connection
    assert outcome == PreparedHop("correct", "wrong:[2000]", "ProgrammingError", moved=True)


@pytest.mark.timeout(60)  # psycopg_pool's open() gives up after 30 s; a hang must not take 120 s
@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_untracked_named_statements_keep_the_pool_from_opening(
    readonly_db,
):
    # when
    outcome = await prepared_after_hop(options=SERVER_PREPARE, max_prepared=0)
    # then: the pool never fills - psycopg_pool logs "prepared statement ... already exists" for
    # its connections' session set-up (open()'s probe connection prepared the same TimeZone
    # statement as `_pg3_0` on that server connection) until open() gives up after 30 s
    assert outcome == PreparedHop(
        "open:OperationalError", "-", "-", moved=None, open_collision=True
    )

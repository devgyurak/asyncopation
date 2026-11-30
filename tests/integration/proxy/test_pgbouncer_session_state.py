"""Session state behind PgBouncer: does what one client sets reach another (issue #89)?

The driver sets state (its connection set-up, or a statement); an observer then asks on the server
connection the driver released, and a holder keeps that one while the driver asks again
(`tests.support.proxy.state_handoff`). Measured, not wished for: transaction pooling leaks.
"""

from tests.support.backends import (
    PGBOUNCER_SESSION_ONLY,
    PGBOUNCER_TRANSACTION_ONLY,
    PROXY_ONLY,
)
from tests.support.drivers import TzCase
from tests.support.proxy import PROBE_SETTING, StateHandoff, state_handoff

pytestmark = PROXY_ONLY

SEOUL = TzCase(True, "Asia/Seoul", "UTC")
TIME_ZONE_SQL = "SELECT current_setting('TimeZone')"
ROLE_SQL = "SELECT current_user::text"
SETTING_SQL = f"SELECT current_setting('{PROBE_SETTING}', true)"
SET_SQL = f"SET {PROBE_SETTING} = 'owner'"
SERVER_DEFAULT_TIME_ZONE = (
    "Etc/UTC"  # the postgres image's TimeZone, what a plain client starts with
)
LOGIN_USER = "asyncopation"


# --------------------------------------------------------------------------- session mode
@PGBOUNCER_SESSION_ONLY
async def test_session_mode_keeps_the_time_zone_with_its_client(readonly_db):
    # when
    outcome = await state_handoff(TIME_ZONE_SQL, case=SEOUL)
    # then
    assert outcome == StateHandoff(
        owner_value="Asia/Seoul",
        observer_shares_server=False,
        observer_value=SERVER_DEFAULT_TIME_ZONE,
        holder_took_owner_server=False,
        owner_moved=False,
        owner_value_after="Asia/Seoul",
    )


@PGBOUNCER_SESSION_ONLY
async def test_session_mode_keeps_the_assumed_role_with_its_client(readonly_db, role):
    # when
    outcome = await state_handoff(ROLE_SQL, options={"assume_role": role})
    # then
    assert outcome == StateHandoff(
        owner_value=role,
        observer_shares_server=False,
        observer_value=LOGIN_USER,
        holder_took_owner_server=False,
        owner_moved=False,
        owner_value_after=role,
    )


@PGBOUNCER_SESSION_ONLY
async def test_session_mode_keeps_a_user_set_with_its_client(readonly_db):
    # when
    outcome = await state_handoff(SETTING_SQL, setup_sql=SET_SQL)
    # then
    assert outcome == StateHandoff(
        owner_value="owner",
        observer_shares_server=False,
        observer_value=None,
        holder_took_owner_server=False,
        owner_moved=False,
        owner_value_after="owner",
    )


# --------------------------------------------------------------------------- transaction mode
@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_tracks_the_time_zone_per_client(readonly_db):
    # when
    outcome = await state_handoff(TIME_ZONE_SQL, case=SEOUL)
    # then: the observer gets the driver's server connection but its own TimeZone, and the driver
    # keeps Asia/Seoul on another server connection (PgBouncer tracks TimeZone)
    assert outcome == StateHandoff(
        owner_value="Asia/Seoul",
        observer_shares_server=True,
        observer_value=SERVER_DEFAULT_TIME_ZONE,
        holder_took_owner_server=True,
        owner_moved=True,
        owner_value_after="Asia/Seoul",
    )


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_leaks_the_assumed_role_to_the_next_client(readonly_db, role):
    # when
    outcome = await state_handoff(ROLE_SQL, options={"assume_role": role})
    # then: the observer runs as the driver's role, and the driver runs as the login user once it
    # lands on another server connection (SET ROLE is not tracked)
    assert outcome == StateHandoff(
        owner_value=role,
        observer_shares_server=True,
        observer_value=role,
        holder_took_owner_server=True,
        owner_moved=True,
        owner_value_after=LOGIN_USER,
    )


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_leaks_a_user_set_to_the_next_client(readonly_db):
    # when
    outcome = await state_handoff(SETTING_SQL, setup_sql=SET_SQL)
    # then
    assert outcome == StateHandoff(
        owner_value="owner",
        observer_shares_server=True,
        observer_value="owner",
        holder_took_owner_server=True,
        owner_moved=True,
        owner_value_after=None,
    )

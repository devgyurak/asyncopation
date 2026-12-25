"""Session state behind PgBouncer: does what one client sets reach another (issue #89)?

The driver sets state (its connection set-up, or a statement); an observer then asks on the server
connection the driver released, and a holder keeps that one while the driver asks again
(`tests.support.proxy.state_handoff`). Measured, not wished for: transaction pooling leaks.
"""

import pytest

from tests.support.backends import (
    PGBOUNCER_ONLY,
    PGBOUNCER_SESSION_ONLY,
    PGBOUNCER_TRANSACTION_ONLY,
)
from tests.support.drivers import TzCase
from tests.support.proxy import (
    PROBE_SETTING,
    ParameterHandoff,
    StateHandoff,
    parameter_handoff,
    server_sessions_tagged_while_open,
    state_handoff,
)

pytestmark = PGBOUNCER_ONLY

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


@PGBOUNCER_SESSION_ONLY
async def test_session_mode_server_sessions_carry_the_clients_application_name(readonly_db):
    # when: a driver with 2 idle client connections tagged by `application_name`
    tagged = await server_sessions_tagged_while_open(2)
    # then: each holds a server session with the tag, so the suite's session counts per
    # application_name (`Sessions.count`) see a session-pooled client's sessions
    assert tagged == 2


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


# PgBouncer 1.26 tracks, with `track_extra_parameters` empty (its default), the parameters
# PostgreSQL reports to the client and a client may change; search_path only from PostgreSQL 18
# (it is not reported before), and lock_timeout is not on the list.
TRACKED = pytest.mark.parametrize(
    ("name", "set_sql", "value", "default"),
    [
        pytest.param(
            "application_name", "SET application_name = 'owner'", "owner", "", id="application_name"
        ),
        pytest.param(
            "client_encoding",
            "SET client_encoding = 'LATIN1'",
            "LATIN1",
            "UTF8",
            id="client_encoding",
        ),
        pytest.param(
            "DateStyle", "SET DateStyle = 'SQL, DMY'", "SQL, DMY", "ISO, MDY", id="DateStyle"
        ),
        pytest.param(
            "default_transaction_read_only",
            "SET default_transaction_read_only = on",
            "on",
            "off",
            id="default_transaction_read_only",
        ),
        pytest.param(
            "IntervalStyle",
            "SET IntervalStyle = 'iso_8601'",
            "iso_8601",
            "postgres",
            id="IntervalStyle",
        ),
        pytest.param(
            "scram_iterations", "SET scram_iterations = 4097", "4097", "4096", id="scram_iterations"
        ),
        pytest.param(
            "standard_conforming_strings",
            "SET standard_conforming_strings = off",
            "off",
            "on",
            id="standard_conforming_strings",
        ),
        pytest.param(
            "TimeZone", "SET TimeZone = 'Asia/Seoul'", "Asia/Seoul", "Etc/UTC", id="TimeZone"
        ),
    ],
)
UNTRACKED = pytest.mark.parametrize(
    ("name", "set_sql", "value"),
    [
        pytest.param("search_path", "SET search_path = pg_catalog", "pg_catalog", id="search_path"),
        pytest.param("lock_timeout", "SET lock_timeout = '7s'", "7s", id="lock_timeout"),
    ],
)


@PGBOUNCER_TRANSACTION_ONLY
@TRACKED
async def test_transaction_mode_tracks_the_reported_parameters_per_client(
    readonly_db, name, set_sql, value, default
):
    # when
    outcome = await parameter_handoff(name, set_sql)
    # then: the observer on the client's former server connection has its own value, and the
    # client has its own again
    assert outcome == ParameterHandoff(
        observer_shares_server=True,
        observer_value=default,
        owner_value_after=value,
        owner_kept_server=True,
    )


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_tracks_the_session_authorization_per_client(readonly_db, role):
    # when
    outcome = await parameter_handoff("session_authorization", f"SET SESSION AUTHORIZATION {role}")
    # then
    assert outcome == ParameterHandoff(
        observer_shares_server=True,
        observer_value=LOGIN_USER,
        owner_value_after=role,
        owner_kept_server=True,
    )


@PGBOUNCER_TRANSACTION_ONLY
@UNTRACKED
async def test_transaction_mode_leaks_a_parameter_it_does_not_track(
    readonly_db, name, set_sql, value
):
    # when
    outcome = await parameter_handoff(name, set_sql)
    # then: on PostgreSQL 17 search_path is not reported, so it leaks like any other setting; the
    # client sees its value again because it gets the same server connection back (LIFO)
    assert outcome == ParameterHandoff(
        observer_shares_server=True,
        observer_value=value,
        owner_value_after=value,
        owner_kept_server=True,
    )

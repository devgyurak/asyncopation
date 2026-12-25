"""Pins behind PgBouncer (issue #89; ADR-0001 Decisions 2, 6c and 10).

A pin is one client connection. `pin_sessions`: two statements on a pin with a holder taking a
server connection between them; do both run in the same server session?
"""

from tests.support.backends import (
    PGBOUNCER_ONLY,
    PGBOUNCER_SESSION_ONLY,
    PGBOUNCER_TRANSACTION_ONLY,
)
from tests.support.proxy import pin_sessions

pytestmark = PGBOUNCER_ONLY


@PGBOUNCER_SESSION_ONLY
async def test_session_mode_a_pin_without_a_transaction_keeps_its_server_session(async_env):
    # when
    outcome = await pin_sessions(transactional=False)
    # then
    assert (outcome.same_server, outcome.holder_took_pin_server) == (True, False)


@PGBOUNCER_SESSION_ONLY
async def test_session_mode_a_pin_inside_a_transaction_keeps_its_server_session(async_env):
    # when
    outcome = await pin_sessions(transactional=True)
    # then
    assert (outcome.same_server, outcome.holder_took_pin_server) == (True, False)


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_a_pin_without_a_transaction_changes_server_session(async_env):
    # when
    outcome = await pin_sessions(transactional=False)
    # then: between two statements the pin's server connection went to the holder
    assert (outcome.same_server, outcome.holder_took_pin_server) == (False, True)


@PGBOUNCER_TRANSACTION_ONLY
async def test_transaction_mode_a_pin_inside_a_transaction_keeps_its_server_session(async_env):
    # when
    outcome = await pin_sessions(transactional=True)
    # then
    assert (outcome.same_server, outcome.holder_took_pin_server) == (True, False)

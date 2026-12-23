"""Sessions behind ProxySQL with multiplexing (docs/proxy-measurements.md, ProxySQL)."""

from __future__ import annotations

import pytest

from tests.support.backends import PROXYSQL_ONLY
from tests.support.proxysql import (
    CONFIGURED,
    bare_connection_id,
    measurement_lock_is_free,
    pin_threads,
    pool_mapping,
    proxy_variables,
    recorded_version,
    running_version,
    runtime_variables,
    state_handoff,
    stream_start,
)

pytestmark = [PROXYSQL_ONLY, pytest.mark.usefixtures("django_db_setup")]


async def test_the_running_proxysql_is_the_recorded_version():
    # when
    running = await running_version()
    # then
    assert running == recorded_version()


async def test_the_measured_variables_have_their_configured_values():
    # when
    variables = await runtime_variables()
    # then
    assert variables == CONFIGURED


async def test_a_second_run_cannot_take_the_measurement_lock():
    # when
    free = await measurement_lock_is_free()
    # then
    assert free is False


async def test_the_bare_connection_id_is_the_proxys_own():
    # when
    handshake, bare, thread = await bare_connection_id()
    # then
    assert (bare == handshake, thread == handshake) == (True, False)


@pytest.mark.parametrize(
    ("set_sql", "probe", "value"),
    [
        pytest.param("SET time_zone = '+09:00'", "SELECT @@time_zone", "+09:00", id="time-zone"),
        pytest.param(
            "SET sql_mode = 'NO_BACKSLASH_ESCAPES'",
            "SELECT @@sql_mode",
            "NO_BACKSLASH_ESCAPES",
            id="sql-mode",
        ),
        pytest.param("SET SQL_AUTO_IS_NULL = 1", "SELECT @@sql_auto_is_null", 1, id="auto-is-null"),
        pytest.param(
            "SET SESSION lock_wait_timeout = 7", "SELECT @@lock_wait_timeout", 7, id="lock-timeout"
        ),
    ],
)
async def test_replayed_state_follows_its_client_to_another_thread(set_sql, probe, value):
    # when: a client with the same state takes the thread
    seen = await state_handoff(set_sql, probe, twin=True)
    # then
    assert (seen.held, seen.taken, seen.moved) == (0, True, True)
    assert (seen.owner, seen.taker, seen.other != value) == (value, value, True)


async def test_the_isolation_level_follows_its_client_and_leaves_the_thread():
    # when: a client that set nothing takes the thread
    seen = await state_handoff(
        "SET SESSION TRANSACTION ISOLATION LEVEL SERIALIZABLE",
        "SELECT @@transaction_isolation",
        twin=False,
    )
    # then
    assert (seen.held, seen.taken, seen.moved) == (0, True, True)
    assert (seen.owner, seen.taker, seen.other) == (
        "SERIALIZABLE",
        "READ-COMMITTED",
        "READ-COMMITTED",
    )


@pytest.mark.parametrize(
    ("set_sql", "probe", "value"),
    [
        pytest.param("SET @probe = 7", "SELECT @probe", 7, id="user-variable"),
        pytest.param(
            "SET div_precision_increment = 9",
            "SELECT @@div_precision_increment",
            9,
            id="another-setting",
        ),
        pytest.param(
            "SELECT GET_LOCK('asyncopation_probe', 1)",
            "SELECT IS_USED_LOCK('asyncopation_probe') = CONNECTION_ID()",
            1,
            id="named-lock",
        ),
    ],
)
async def test_other_state_keeps_the_thread_with_its_client(set_sql, probe, value):
    # when
    seen = await state_handoff(set_sql, probe, twin=False)
    # then
    assert (seen.held, seen.taken, seen.moved) == (1, False, False)
    assert (seen.owner, seen.other != value) == (value, True)


async def test_statements_outside_a_transaction_may_change_threads():
    # when
    seen = await pin_threads(transactional=False)
    # then
    assert (seen.taken, seen.second == seen.first) == (True, False)


async def test_a_transaction_stays_on_one_thread():
    # when
    seen = await pin_threads(transactional=True)
    # then
    assert (seen.taken, seen.second == seen.first) == (False, True)


async def test_without_multiplexing_a_borrow_keeps_its_thread():
    # when
    async with proxy_variables(multiplexing="false"):
        seen = await pin_threads(transactional=False)
    # then: the thread's number is still not the client's
    assert (seen.second == seen.first, seen.client_id == seen.first) == (True, False)


@pytest.mark.parametrize(
    ("width", "threshold", "early"),
    [
        pytest.param(10_000, "4194304", False, id="below-the-default-threshold"),
        pytest.param(400_000, "4194304", True, id="above-the-default-threshold"),
        pytest.param(10_000, "65536", True, id="above-a-lower-threshold"),
    ],
)
async def test_the_proxy_holds_a_stream_back_until_its_threshold(width, threshold, early):
    # when: 40 rows of `width` bytes, one every 0.1 s
    async with proxy_variables(threshold_resultset_size=threshold):
        seen = await stream_start(width=width)
    # then
    assert (seen.first_row_early, seen.numbers) == (early, list(range(1, 41)))


async def test_only_open_transactions_use_server_connections():
    # when
    seen = await pool_mapping(clients=4, busy=3)
    # then
    assert (seen.idle, seen.in_transactions, seen.after_close) == (0, 3, 0)

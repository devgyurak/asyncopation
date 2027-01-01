"""MySQL/MariaDB: `setup()` and the first query are bounded on a server that stops answering (#177)."""

from asyncio import CancelledError

import pytest
from django.db import OperationalError

from tests.support.mysql_driver_drift import my_config
from tests.support.mysql_login_timeout import (
    PASSWORD,
    SlowPassword,
    cancel_open_during_password_then_retry,
    cancel_open_then_retry,
    cancel_setup_during_min_size_fill,
    cancel_tls_open,
    compare_silent_server_with_django,
    compare_slow_init_command_with_django,
    configured_alias,
    driver_for,
    fail_then_retry,
    first_query_error,
    open_error,
    open_failing,
    open_fill_and_borrow_with_slow_password,
    open_normally,
    open_then_borrow_with_slow_password,
    open_with_hanging_password,
    open_with_slow_options_password_creator,
    open_with_slow_password,
    report_after_login_timeout,
    setup_error,
    setup_fails_then_retries,
    stall_server,
    time_out_tls_open,
    tls_options,
    tls_stall_server,
)

TIMEOUT = 0.15


def test_the_login_limit_defaults_to_asyncmys_ten_seconds():
    # when
    config = my_config()
    # then
    assert config.connect_timeout == 10.0


@pytest.mark.parametrize(
    ("option", "expected"),
    [pytest.param(5, 5.0, id="int"), pytest.param(2.5, 2.5, id="float")],
)
def test_the_login_limit_comes_from_connect_timeout(option, expected):
    # when
    config = my_config({"connect_timeout": option})
    # then
    assert config.connect_timeout == expected


@pytest.mark.timeout(5)
@pytest.mark.parametrize(
    ("option", "expected"),
    [
        pytest.param(0, ValueError, id="zero"),
        pytest.param(False, ValueError, id="false"),
        pytest.param(True, ValueError, id="true"),
        pytest.param(float("inf"), ValueError, id="inf"),
        pytest.param(float("nan"), ValueError, id="nan"),
        pytest.param(10**12, ValueError, id="too-large"),
        pytest.param("10", TypeError, id="numeric-text"),
        pytest.param("five", TypeError, id="text"),
    ],
)
async def test_an_invalid_connect_timeout_is_rejected_before_any_connection(option, expected):
    # given
    async with stall_server() as server:
        driver = driver_for(server, options={"connect_timeout": option})
        # when
        failure = await open_failing(driver, server)
    # then
    assert type(failure.error) is expected
    assert failure.accepted == 0


@pytest.mark.timeout(5)
@pytest.mark.parametrize(
    "stall_point",
    [
        pytest.param("connect", id="after-connect"),
        pytest.param("greeting", id="after-greeting"),
        pytest.param("query", id="first-query"),
        pytest.param("select", id="probe-query"),
    ],
)
async def test_a_stalled_open_raises_operational_error_2013_within_the_limit(stall_point):
    # given
    async with stall_server(stall_all=stall_point) as server:
        driver = driver_for(server, options={"connect_timeout": TIMEOUT})
        # when
        failure = await open_failing(driver, server)
    # then
    assert type(failure.error) is OperationalError
    assert failure.error.args == (
        2013,
        "Lost connection to MySQL server during login for 'default' "
        "(connect_timeout of 0.15 seconds expired)",
    )
    assert TIMEOUT * 0.5 < failure.elapsed < 1.0
    assert failure.driver_open is False
    assert failure.open_connections == 0
    assert failure.disconnect is True


@pytest.mark.timeout(5)
async def test_a_stalled_tls_handshake_raises_operational_error_within_the_limit():
    # given
    async with stall_server(tls=True, stall_all="tls") as server:
        driver = driver_for(server, options={"connect_timeout": TIMEOUT, **tls_options()})
        # when
        failure = await open_failing(driver, server)
    # then: either asyncmy's own TLS deadline (2003) or the outer one (2013) ends it within the limit
    assert type(failure.error) is OperationalError
    assert failure.error.args[0] in (2003, 2013)
    assert TIMEOUT * 0.5 < failure.elapsed < 1.0
    assert failure.driver_open is False
    assert failure.open_connections == 0


@pytest.mark.timeout(5)
@pytest.mark.parametrize(
    "extra",
    [
        pytest.param({}, id="probe-query"),
        pytest.param({"init_command": "SELECT 1"}, id="init-command"),
    ],
)
async def test_a_tls_login_stalled_at_a_query_closes_the_socket_immediately(tmp_path, extra):
    # given: TLS and auth complete; the server stops reading at a login query
    async with tls_stall_server(tmp_path) as server:
        options = {"connect_timeout": 0.8, "ssl": {"ca": server.ca}, **extra}
        driver = driver_for(server, options=options)
        # when
        error, _elapsed = await open_error(driver)
        reached = await server.wait_reached(within=1.0)
        closed = await server.wait_peer_closed(within=1.0)
    # then: the timeout aborts the TLS transport instead of waiting 30 s for close_notify
    assert type(error) is OperationalError
    assert error.args[0] == 2013
    assert reached is True
    assert closed is True


@pytest.mark.timeout(5)
async def test_cancelling_a_tls_login_stalled_at_the_probe_query_closes_the_socket(tmp_path):
    # given: the server stops reading at the probe SELECT after TLS and connect() finished
    async with tls_stall_server(tmp_path) as server:
        driver = driver_for(server, options={"connect_timeout": 5, "ssl": {"ca": server.ca}})
        # when
        outcome = await cancel_tls_open(driver, server)
    # then
    assert type(outcome.error) is CancelledError
    assert outcome.reached is True
    assert outcome.closed is True


@pytest.mark.timeout(5)
async def test_an_outer_timeout_during_a_tls_probe_query_closes_the_socket_immediately(tmp_path):
    # given: the caller's own deadline is shorter than connect_timeout
    async with tls_stall_server(tmp_path) as server:
        driver = driver_for(server, options={"connect_timeout": 5, "ssl": {"ca": server.ca}})
        # when
        outcome = await time_out_tls_open(driver, server)
    # then: the caller's timeout propagates unchanged and the transport is aborted
    assert type(outcome.error) is TimeoutError
    assert outcome.reached is True
    assert outcome.closed is True


@pytest.mark.timeout(5)
async def test_setup_times_out_on_a_silent_server():
    # given
    async with stall_server(stall_all="connect") as server:
        # when
        async with configured_alias(server, connect_timeout=TIMEOUT):
            error = await setup_error()
        active = server.active
    # then
    assert type(error) is OperationalError
    assert error.args[0] == 2013
    assert active == 0


@pytest.mark.timeout(5)
async def test_the_first_query_without_setup_times_out_on_a_silent_server():
    # given
    async with stall_server(stall_all="connect") as server:
        # when
        async with configured_alias(server, connect_timeout=TIMEOUT):
            error = await first_query_error()
        active = server.active
    # then
    assert type(error) is OperationalError
    assert error.args[0] == 2013
    assert active == 0


@pytest.mark.timeout(5)
async def test_a_stalled_second_min_size_connection_times_out_and_closes_the_first():
    # given: probe is connection 1, the first min_size fill is connection 2, the second stalls
    async with stall_server(stall_on={3: "query"}) as server:
        driver = driver_for(
            server,
            options={"connect_timeout": TIMEOUT},
            pool={"min_size": 2, "max_size": 2},
        )
        # when
        failure = await open_failing(driver, server)
    # then
    assert type(failure.error) is OperationalError
    assert failure.error.args[0] == 2013
    assert failure.accepted == 3
    assert failure.driver_open is False
    assert failure.open_connections == 0


@pytest.mark.timeout(10)
async def test_a_failed_open_can_be_retried_after_a_timeout():
    # given
    async with stall_server() as server:
        # when
        outcome = await fail_then_retry(
            server,
            options={"connect_timeout": TIMEOUT},
            stall_all="greeting",
            pool={"min_size": 1, "max_size": 1},
        )
    # then
    assert type(outcome.failure.error) is OperationalError
    assert outcome.error is None
    assert outcome.idle == 1
    assert outcome.active == 0


@pytest.mark.timeout(10)
async def test_setup_can_be_retried_after_a_timeout():
    # given
    async with (
        stall_server(stall_all="greeting") as server,
        configured_alias(server, connect_timeout=TIMEOUT),
    ):
        # when
        first, second = await setup_fails_then_retries(server)
    # then
    assert type(first) is OperationalError
    assert first.args[0] == 2013
    assert second is None


@pytest.mark.timeout(10)
async def test_cancelling_setup_during_a_min_size_connection_closes_everything_and_retries():
    # given: probe is connection 1, the first fill is connection 2, connection 3 stalls
    async with (
        stall_server(stall_on={3: "greeting"}) as server,
        configured_alias(
            server, connect_timeout=5, pool={"min_size": 2, "max_size": 2, "timeout": 2.0}
        ),
    ):
        # when
        outcome = await cancel_setup_during_min_size_fill(server)
    # then
    assert outcome.cancelled is True
    assert outcome.error is None
    assert outcome.active == 0
    assert outcome.retry_error is None
    assert outcome.retry_active == 0


@pytest.mark.timeout(10)
async def test_a_normal_server_opens_and_closes_unchanged():
    # given
    async with stall_server() as server:
        driver = driver_for(
            server,
            options={"connect_timeout": 1.0},
            pool={"min_size": 1, "max_size": 1},
        )
        # when
        outcome = await open_normally(driver, server)
    # then
    assert outcome.error is None
    assert outcome.idle == 1
    assert outcome.in_use == 0
    assert outcome.active == 0
    assert outcome.accepted == 2


@pytest.mark.timeout(5)
async def test_each_min_size_connection_gets_its_own_fresh_login_deadline():
    # given: each connection's first query is slower than half the limit; the total exceeds it
    async with stall_server(query_delay=0.25) as server:
        driver = driver_for(
            server,
            options={"connect_timeout": 0.5},
            pool={"min_size": 2, "max_size": 2},
        )
        # when
        outcome = await open_normally(driver, server)
    # then
    assert outcome.error is None
    assert outcome.idle == 2
    assert outcome.accepted == 3


@pytest.mark.timeout(10)
async def test_a_login_slower_than_max_idle_still_opens_one_connection_per_deadline():
    # given: the login takes 1.05 s, longer than max_idle=1; the former incremental
    # fill_free_pool recycled the first free member and opened two under one deadline
    async with stall_server(query_delay=1.05) as server:
        driver = driver_for(
            server,
            options={"connect_timeout": 1.5},
            pool={"min_size": 2, "max_size": 2, "max_idle": 1},
        )
        # when
        outcome = await open_normally(driver, server)
    # then
    assert outcome.error is None
    assert outcome.idle == 2
    assert outcome.accepted == 3


@pytest.mark.timeout(10)
async def test_cancelling_the_caller_propagates_and_leaves_nothing_open():
    # given
    async with stall_server(stall_all="greeting") as server:
        # when
        outcome = await cancel_open_then_retry(server, outer_timeout=None)
    # then
    assert outcome.cancelled is True
    assert outcome.error is None
    assert outcome.active == 0
    assert outcome.retry_error is None
    assert outcome.retry_idle == 1


@pytest.mark.timeout(10)
async def test_an_outer_timeout_propagates_unchanged_and_leaves_nothing_open():
    # given
    async with stall_server(stall_all="greeting") as server:
        # when
        outcome = await cancel_open_then_retry(server, outer_timeout=0.5)
    # then
    assert type(outcome.error) is TimeoutError
    assert outcome.active == 0
    assert outcome.retry_error is None
    assert outcome.retry_idle == 1


@pytest.mark.timeout(10)
async def test_the_login_limit_does_not_count_the_password_functions_time():
    # given
    async with stall_server(stall_all="connect") as server:
        password = SlowPassword("function-password", 0.35)
        # when
        outcome = await open_with_slow_password(
            server, connect_timeout=TIMEOUT, pool_timeout=2.0, password=password
        )
    # then
    assert type(outcome.error) is OperationalError
    assert outcome.error.args[0] == 2013
    assert outcome.calls == 1
    assert outcome.finished_calls == 1
    assert outcome.elapsed >= 0.35
    assert outcome.elapsed < 1.3
    assert outcome.active == 0


@pytest.mark.timeout(5)
async def test_a_slow_password_function_opens_a_normal_server_within_the_pool_timeout():
    # given
    async with stall_server() as server:
        password = SlowPassword("function-password", 0.35)
        # when
        outcome = await open_with_slow_password(
            server, connect_timeout=TIMEOUT, pool_timeout=2.0, password=password
        )
    # then
    assert outcome.error is None
    assert outcome.calls == 1
    assert outcome.finished_calls == 1
    assert outcome.elapsed >= 0.35
    assert outcome.elapsed < 1.3
    assert outcome.active == 0


@pytest.mark.timeout(10)
async def test_a_slow_password_during_min_size_fill_is_excluded_from_each_login():
    # given
    async with stall_server() as server:
        # when: probe + first fill + borrow that grows the pool, each pays the 0.35 s function
        outcome = await open_fill_and_borrow_with_slow_password(server)
    # then
    assert outcome.open_error is None
    assert outcome.borrow_error is None
    assert outcome.calls == 3
    assert outcome.finished_calls == 3
    assert outcome.active == 0
    assert outcome.pool_uses_original_password_function is True
    assert outcome.adapters_cleared is True


@pytest.mark.timeout(5)
async def test_a_slow_options_password_creator_is_counted_in_the_login_limit():
    # given: only ASYNCOPATION["password"] is paused out of connect_timeout
    async with stall_server() as server:
        # when
        outcome = await open_with_slow_options_password_creator(server, connect_timeout=0.15)
    # then
    assert type(outcome.error) is OperationalError
    assert outcome.error.args[0] == 2013
    assert outcome.calls == 1
    assert outcome.finished_calls == 0
    assert outcome.elapsed < 1.0
    assert outcome.accepted == 0
    assert outcome.active == 0


@pytest.mark.timeout(5)
async def test_a_borrow_after_open_does_not_inherit_the_login_deadline():
    # given
    async with stall_server() as server:
        # when
        outcome = await open_then_borrow_with_slow_password(server)
    # then
    assert outcome.open_error is None
    assert outcome.borrow_error is None
    assert outcome.calls == 2
    assert outcome.finished_calls == 2
    assert outcome.active == 0
    assert outcome.pool_uses_original_password_function is True
    assert outcome.borrow_connection_uses_original_password_function is True


@pytest.mark.timeout(10)
async def test_cancelling_during_the_password_function_closes_everything_and_retries():
    # given
    async with stall_server() as server:
        # when
        outcome = await cancel_open_during_password_then_retry(server)
    # then
    assert outcome.cancelled is True
    assert outcome.error is None
    assert outcome.function_cancelled is True
    assert outcome.active == 0
    assert outcome.retry_error is None
    assert outcome.retry_idle == 1
    assert outcome.calls == 3


@pytest.mark.timeout(10)
async def test_the_password_function_is_still_limited_by_the_pool_timeout():
    # given
    async with stall_server() as server:
        # when
        outcome = await open_with_hanging_password(server, connect_timeout=5.0, pool_timeout=0.15)
    # then
    assert type(outcome.error) is TimeoutError
    assert outcome.cause is None
    assert "HangingPassword" in str(outcome.error)
    assert "0.15" in str(outcome.error)
    assert outcome.elapsed < 1.0
    assert outcome.active == 0


@pytest.mark.timeout(5)
@pytest.mark.parametrize(
    "mode",
    [
        pytest.param("setting", id="static-password"),
        pytest.param("function", id="password-function"),
    ],
)
@pytest.mark.parametrize(
    "stall_point",
    [
        pytest.param("connect", id="after-connect"),
        pytest.param("greeting", id="after-greeting"),
        pytest.param("query", id="first-query"),
        pytest.param("select", id="probe-query"),
    ],
)
async def test_the_report_of_a_login_timeout_does_not_show_the_password(mode, stall_point):
    # given
    async with stall_server(stall_all=stall_point) as server:
        # when
        outcome = await report_after_login_timeout(server, mode=mode, secret=PASSWORD)
    # then
    assert type(outcome.error) is OperationalError
    assert "OperationalError" in outcome.html
    assert PASSWORD not in outcome.html


@pytest.mark.timeout(10)
async def test_a_silent_server_times_out_with_the_same_error_class_and_number_as_django():
    # given: mysqlclient takes connect_timeout as integer seconds
    async with stall_server(stall_all="connect") as server:
        # when
        outcome = await compare_silent_server_with_django(server, connect_timeout=1)
    # then
    assert type(outcome.async_error) is OperationalError
    assert type(outcome.sync_error) is OperationalError
    assert outcome.async_error.args[0] == 2013
    assert outcome.sync_error.args[0] == 2013
    assert outcome.async_error.args[1].startswith("Lost connection to MySQL server")
    assert outcome.async_error.args[1].endswith("(connect_timeout of 1 second expired)")
    assert outcome.sync_error.args[1].startswith("Lost connection to MySQL server")
    assert outcome.async_elapsed < 1.8
    assert outcome.sync_elapsed < 1.8


@pytest.mark.timeout(10)
async def test_a_slow_init_command_now_fails_for_the_driver_where_django_still_succeeds():
    # given
    async with stall_server(query_delay=1.3) as server:
        # when
        outcome = await compare_slow_init_command_with_django(server, connect_timeout=1)
    # then
    assert type(outcome.async_error) is OperationalError
    assert outcome.async_error.args[0] == 2013
    assert outcome.async_elapsed < 1.8
    assert outcome.sync_error is None
    assert outcome.sync_elapsed >= 1.2

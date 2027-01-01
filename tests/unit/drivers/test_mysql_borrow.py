"""`MySQLDriver.connection()` against a fake pool: health checks, a closing pool, pool kwargs."""

import asyncio

from django.db import OperationalError

from tests.support.mysql_fakes import (
    acquire_error_when_the_pool_is_closing,
    borrow_past_a_dead_idle_connection,
    borrow_timeout_with_stale_password_diagnostic,
    borrow_with_a_cancelled_ping,
    cancel_during_pool_drain_cleanup,
    close_stuck_pool,
    create_pool_kwargs,
    open_and_fill,
    open_with_server_version,
)


async def test_a_failing_ping_drops_the_connection_and_serves_the_next_one():
    # when
    outcome = await borrow_past_a_dead_idle_connection(health_checks=True)
    # then
    assert outcome.served is outcome.good


async def test_a_connection_that_failed_its_ping_is_closed_and_handed_back_to_the_pool():
    # when
    outcome = await borrow_past_a_dead_idle_connection(health_checks=True)
    # then
    assert outcome.bad.closed is True
    assert outcome.pool.released[0] is outcome.bad


async def test_the_health_check_pings_without_reconnecting():
    # when
    outcome = await borrow_past_a_dead_idle_connection(health_checks=True)
    # then
    assert outcome.bad.ping_calls == [False]
    assert outcome.good.ping_calls == [False]


async def test_ping_is_not_called_when_health_checks_are_off():
    # when
    outcome = await borrow_past_a_dead_idle_connection(health_checks=False)
    # then
    assert outcome.served is outcome.bad
    assert outcome.bad.ping_calls == []
    assert outcome.bad.closed is False


async def test_a_cancel_during_the_ping_drops_the_connection_and_propagates():
    # when
    outcome = await borrow_with_a_cancelled_ping()
    # then
    assert outcome.cancelled is True
    assert outcome.error is None
    assert outcome.raw.closed is True
    assert outcome.pool.released == [outcome.raw]


async def test_an_acquire_racing_close_raises_operational_error_naming_the_closed_pool():
    # when
    error = await acquire_error_when_the_pool_is_closing()
    # then
    assert type(error) is OperationalError
    assert "is closed" in str(error)


async def test_max_idle_reaches_asyncmy_as_pool_recycle():
    # when
    kwargs = await create_pool_kwargs({"max_idle": 600, "min_size": 2, "max_size": 5})
    # then
    assert kwargs["pool_recycle"] == 600
    assert (kwargs["minsize"], kwargs["maxsize"]) == (0, 5)


async def test_min_size_connections_are_filled_after_the_empty_pool_is_created():
    # when
    outcome = await open_and_fill()
    # then
    assert outcome.error is None
    assert outcome.create_minsize == 0
    assert outcome.pool_minsize == 2
    assert outcome.connections == 2
    assert outcome.driver_open is True


async def test_a_failed_warm_up_closes_the_pool_and_raises_the_function_s_error():
    # given
    from asyncopation.drivers.passwords import PasswordCallError

    expected = ValueError("the token service did not answer")
    # when
    outcome = await open_and_fill(PasswordCallError(expected))
    # then
    assert outcome.error is expected
    assert outcome.closed is True
    assert outcome.waited is True
    assert outcome.driver_open is False


async def test_a_cancelled_warm_up_closes_the_pool():
    # when
    outcome = await open_and_fill(asyncio.CancelledError())
    # then
    assert isinstance(outcome.error, asyncio.CancelledError)
    assert outcome.closed is True
    assert outcome.waited is True
    assert outcome.driver_open is False


async def test_the_pool_runs_set_sql_auto_is_null_when_the_server_has_it_enabled():
    # when
    kwargs = await create_pool_kwargs({}, sql_auto_is_null=True)
    # then
    assert "SET SQL_AUTO_IS_NULL = 0" in kwargs["init_command"]


async def test_the_pool_does_not_run_it_when_the_server_has_it_disabled():
    # when
    kwargs = await create_pool_kwargs({}, sql_auto_is_null=False)
    # then
    assert "SQL_AUTO_IS_NULL" not in kwargs["init_command"]


async def test_a_server_version_that_cannot_be_parsed_creates_no_pool_and_leaves_the_driver_closed():
    # when
    error, pool_created, is_open = await open_with_server_version("garbage")
    # then
    assert error is not None
    assert "Unable to determine MySQL version" in str(error)
    assert "garbage" in str(error)
    assert pool_created is False
    assert is_open is False


async def test_a_static_borrow_timeout_does_not_use_another_alias_password_diagnostic():
    # when
    outcome = await borrow_timeout_with_stale_password_diagnostic()
    # then
    assert type(outcome.error) is OperationalError
    assert outcome.cause is not outcome.stale
    assert "tokens" not in str(outcome.cause)


async def test_a_stuck_warm_up_drain_is_bounded_and_closes_connections_abruptly(monkeypatch):
    # when
    outcome = await close_stuck_pool(monkeypatch)
    # then
    assert outcome.wait_started is True
    assert outcome.elapsed < 1.0
    assert outcome.free_closed == [True, True]


async def test_a_cancel_during_the_second_cleanup_loop_is_not_swallowed(monkeypatch):
    # when
    outcome = await cancel_during_pool_drain_cleanup(monkeypatch)
    # then
    assert outcome.cancelled is True
    assert outcome.connections_closed == [True, True]

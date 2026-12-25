"""Lifecycle, registry and probe against a real MySQL/MariaDB (ADR-0004 Validation)."""

import asyncio

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import Error as DjangoDbError

from asyncopation.compile.mysql import MySQLCompileWrapper
from asyncopation.compile.server_info import MySQLServerInfo
from asyncopation.connection import close, configure, registry, setup
from asyncopation.connection.lifecycle import compile_wrapper, ensure_driver
from asyncopation.drivers.base import PoolStats
from tests.support.lifecycle.fakes import counts
from tests.support.lifecycle.helpers import (
    aliases_of,
    distinct,
    failing,
    injected_aliases,
    last_prepared_name,
    prepared_names,
)
from tests.support.lifecycle.live import (
    ensure_after_rename,
    live_database_name,
    rename_then_restore,
)
from tests.support.lifecycle.loops import open_in_second_loop
from tests.support.lifecycle.mysql import (
    attempts_listing_tables_through_the_injected_wrapper,
    compile_attempts_with_injected_wrapper,
    current_database_of_driver,
    fail_first_open_then_recover,
    pool_stats_of,
    pool_threads_during_setup_and_after_close,
    registry_and_sync_server_data,
    registry_and_sync_server_data_with_init_command,
    server_info_and_driver_data,
)
from tests.support.lifecycle.scenarios import ensure_many
from tests.support.mysql_env import MYSQL_FAMILY

pytestmark = MYSQL_FAMILY


async def test_setup_on_a_mysql_alias_opens_one_driver_for_the_running_loop(spy):
    # when
    await setup()
    # then
    assert registry.entries() == [("default", asyncio.get_running_loop())]


async def test_compiling_after_setup_makes_no_sync_connection_attempt(spy):
    # given
    await setup()
    # when
    attempts = compile_attempts_with_injected_wrapper("default")
    # then
    assert attempts == 0
    assert injected_aliases(spy) == ["default"]


async def test_the_compile_wrapper_of_a_mysql_alias_after_setup_is_the_mysql_one(spy):
    # given
    await setup()
    # when
    wrapper = compile_wrapper("default")
    # then
    assert isinstance(wrapper, MySQLCompileWrapper)


async def test_concurrent_first_calls_without_setup_share_one_driver(spy):
    # when
    drivers = await ensure_many("default", 20)
    # then
    assert distinct(drivers) == 1


async def test_concurrent_first_calls_without_setup_open_and_probe_once(spy):
    # when
    await ensure_many("default", 20)
    # then
    assert counts(spy)["built"] == 1
    assert counts(spy)["opens"] == 1
    assert counts(spy)["probes"] == 1


async def test_the_probe_result_equals_djangos_sync_mysql_server_data(spy):
    # when
    result = await registry_and_sync_server_data()
    # then
    assert result.async_value == result.sync_value


async def test_the_probe_result_is_a_mysql_server_info(spy):
    # given
    await ensure_driver("default")
    # when
    info = registry.server_info("default")
    # then
    assert isinstance(info, MySQLServerInfo)


async def test_the_probe_result_reflects_an_init_command_that_changes_sql_mode(spy_env):
    # when
    result = await registry_and_sync_server_data_with_init_command("SET sql_mode='ANSI'")
    # then
    assert result.async_value == result.sync_value
    assert "ANSI_QUOTES" in result.async_value["sql_mode"]


async def test_the_probe_runs_once_per_process(spy):
    # given
    await ensure_driver("default")
    # when
    await ensure_driver("default")
    # then
    assert spy.probes == 1


async def test_failed_first_open_leaves_no_entry_and_no_server_info(spy):
    # when
    outcome = await fail_first_open_then_recover("default")
    # then
    assert (outcome.entries_after_failure, outcome.server_info_after_failure) == ([], None)


async def test_failed_first_open_raises_a_django_database_error(spy):
    # when
    outcome = await fail_first_open_then_recover("default")
    # then
    assert isinstance(outcome.error, DjangoDbError)


async def test_open_is_retried_with_the_corrected_config(spy):
    # when
    outcome = await fail_first_open_then_recover("default")
    # then
    assert (
        aliases_of(outcome.entries_after_recovery),
        outcome.server_info_after_recovery is not None,
    ) == (["default"], True)


async def test_closing_the_driver_leaves_zero_pool_stats(spy):
    # given
    driver = await ensure_driver("default")
    # when
    await close()
    # then
    assert pool_stats_of(driver) == PoolStats(in_use=0, idle=0, waiting=0)


async def test_close_removes_the_entries_of_the_loop(spy):
    # given
    await setup()
    # when
    await close()
    # then
    assert registry.entries() == []


async def test_close_ends_every_server_thread_of_the_pool(spy):
    # when
    during, after = await pool_threads_during_setup_and_after_close()
    # then
    assert during >= 1
    assert after == 0


async def test_a_rename_after_configure_is_refused_instead_of_reaching_the_old_database(spy):
    # when / then
    with pytest.raises(ImproperlyConfigured, match="changed since configure"):
        await ensure_after_rename("default")


async def test_a_refused_rename_leaves_no_entry(spy):
    # given
    await failing(ensure_after_rename("default"), ImproperlyConfigured)
    # when
    entries = registry.entries()
    # then
    assert entries == []


async def test_a_second_event_loop_gets_its_own_driver(spy):
    # given
    main = await ensure_driver("default")
    # when
    second = await open_in_second_loop("default")
    # then
    assert second.driver is not main


async def test_a_second_event_loop_lists_two_entries_while_open(spy):
    # given
    await ensure_driver("default")
    # when
    second = await open_in_second_loop("default")
    # then
    assert len(second.entries_inside) == 2


async def test_the_probe_runs_once_per_process_across_loops(spy):
    # given
    await ensure_driver("default")
    # when
    await open_in_second_loop("default")
    # then
    assert spy.probes == 1


async def test_the_server_info_is_derived_from_the_server_data_the_driver_read(spy):
    # when
    info, server_data = await server_info_and_driver_data("default")
    # then
    assert info == server_data


async def test_configure_again_reflects_the_test_database_name(spy_env):
    # when
    await rename_then_restore(spy_env)
    # then
    assert last_prepared_name(spy_env) == live_database_name()
    assert "renamed_before_test_db" in prepared_names(spy_env)


async def test_configure_after_a_driver_is_open_raises_runtime_error(spy):
    # given
    await ensure_driver("default")
    # when / then
    with pytest.raises(RuntimeError):
        configure()


async def test_the_counter_sees_django_introspection_through_the_injected_wrapper(spy):
    # given
    await setup()
    # when
    attempts = attempts_listing_tables_through_the_injected_wrapper("default")
    # then: the control for `test_compiling_after_setup_makes_no_sync_connection_attempt`
    assert attempts == 1


async def test_the_driver_opened_after_configure_reaches_the_test_database(spy):
    # when
    name = await current_database_of_driver("default")
    # then
    assert name == live_database_name()

"""``asyncopation.connection.pool_stats()``: the counters of a pool as a public function (ADR-0004 Decision 6)."""

import pytest
from django.core.exceptions import ImproperlyConfigured

from asyncopation import connection
from asyncopation.connection import PoolStats, close, configure, pool_stats, registry
from asyncopation.drivers import base
from tests.support.lifecycle.loops import run_in_thread_loop
from tests.support.pool_stats import (
    modules_after_importing_it,
    read_in_a_task,
    stats_of_two_loops,
    stats_while_closing,
)


@pytest.mark.parametrize("arguments", [(), ("default",)])
async def test_it_gives_the_counters_of_the_open_pool(opened, arguments):
    # when
    stats = pool_stats(*arguments)
    # then
    assert stats == opened.script.stats


async def test_a_named_alias_is_the_one_that_is_read(opened):
    # when
    opened_one, other = pool_stats("default"), pool_stats("other")
    # then
    assert opened_one == opened.script.stats
    assert other == PoolStats(in_use=0, idle=0, waiting=0)


async def test_another_event_loop_with_a_pool_of_its_own_sees_that_one(configured):
    # when
    here, there = await stats_of_two_loops("default")
    # then
    assert here == PoolStats(in_use=0, idle=0, waiting=0)
    assert there == configured.script.stats


async def test_a_task_of_the_loop_reads_the_same_pool(opened):
    # when
    stats = await read_in_a_task()
    # then
    assert stats == opened.script.stats


async def test_a_pool_that_is_not_open_has_zeros_and_stays_closed(configured):
    # when
    stats = pool_stats("default")
    # then
    assert stats == PoolStats(in_use=0, idle=0, waiting=0)
    assert (configured.recorder.open_attempts, registry.is_empty()) == (0, True)


async def test_a_closed_pool_has_zeros(opened):
    # given
    await close()
    # when
    stats = pool_stats("default")
    # then
    assert stats == PoolStats(in_use=0, idle=0, waiting=0)


async def test_a_pool_that_is_being_closed_has_zeros(opened):
    # when
    stats = await stats_while_closing(opened)
    # then
    assert stats == PoolStats(in_use=0, idle=0, waiting=0)


async def test_another_event_loop_does_not_see_the_pool(opened):
    # when
    stats = await run_in_thread_loop(read_in_a_task())
    # then
    assert stats == PoolStats(in_use=0, idle=0, waiting=0)


async def test_an_unknown_alias_is_refused(configured):
    # when / then
    with pytest.raises(ImproperlyConfigured, match="unknown database alias 'missing'"):
        pool_stats("missing")


async def test_an_engine_without_a_driver_is_refused(fake):
    # given
    fake.use_unsupported_engine("other")
    configure()
    # when / then
    with pytest.raises(ImproperlyConfigured, match="is not supported"):
        pool_stats("other")


async def test_an_alias_whose_settings_cannot_be_used_is_refused(fake):
    # given
    fake.add_broken_alias("broken", ImportError("No module named 'psycopg'"))
    configure()
    # when / then
    with pytest.raises(ImproperlyConfigured, match="'broken' cannot be used"):
        pool_stats("broken")


async def test_it_is_refused_before_configure(fake):
    # when / then
    with pytest.raises(ImproperlyConfigured, match="not configured"):
        pool_stats()


def test_it_is_refused_without_a_running_event_loop(configured):
    # when / then
    with pytest.raises(RuntimeError, match=r"pool_stats\(\) .* running event loop"):
        pool_stats()


@pytest.mark.parametrize("name", ["pool_stats", "PoolStats"])
def test_the_names_are_public(name):
    # when
    listed = name in connection.__all__
    # then
    assert listed
    assert connection.PoolStats is base.PoolStats


def test_importing_it_imports_no_driver():
    # when
    imported = modules_after_importing_it()
    # then
    assert imported.isdisjoint({"psycopg", "psycopg_pool", "asyncmy", "oracledb"})

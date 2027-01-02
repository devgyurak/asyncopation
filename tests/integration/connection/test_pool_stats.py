"""``asyncopation.connection.pool_stats()`` counts the same way on every database (ADR-0004 Decision 6)."""

from asyncopation.connection import PoolStats
from tests.support.pool_stats import (
    a_task_waits_for_the_only_connection,
    in_rolled_back,
    one_of_two_lent,
    the_first_connection_is_being_opened,
)


async def test_a_lent_connection_is_in_use(spy_env):
    # when
    seen = await one_of_two_lent()
    # then
    assert seen.before == PoolStats(in_use=0, idle=2, waiting=0)
    assert seen.during == PoolStats(in_use=1, idle=1, waiting=0)
    assert seen.after == PoolStats(in_use=0, idle=2, waiting=0)


async def test_a_task_that_waits_for_a_connection_is_counted(spy_env):
    # when
    seen = await a_task_waits_for_the_only_connection()
    # then
    assert seen.before == PoolStats(in_use=0, idle=1, waiting=0)
    assert seen.during == PoolStats(in_use=1, idle=0, waiting=1)
    assert seen.after == PoolStats(in_use=0, idle=1, waiting=0)


async def test_a_connection_that_is_being_opened_is_in_use_and_waited_for(spy_env):
    # when
    seen = await the_first_connection_is_being_opened()
    # then
    assert seen.before == PoolStats(in_use=0, idle=0, waiting=0)
    assert seen.during == PoolStats(in_use=1, idle=0, waiting=1)
    assert seen.after == PoolStats(in_use=0, idle=1, waiting=0)


async def test_rolled_back_holds_one_connection_of_the_pool(spy_env):
    # when
    seen, waited = await in_rolled_back()
    # then
    assert waited
    assert seen.before == PoolStats(in_use=0, idle=2, waiting=0)
    assert seen.during == PoolStats(in_use=1, idle=1, waiting=0)
    assert seen.after == PoolStats(in_use=0, idle=2, waiting=0)

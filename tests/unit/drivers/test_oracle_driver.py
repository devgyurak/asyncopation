"""The Oracle driver without a server: its pool, its transactions, and what a cancel does (ADR-0024)."""

import asyncio

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, InterfaceError, OperationalError

from asyncopation.drivers.base import PoolStats
from asyncopation.drivers.oracle import OracleDriver
from asyncopation.drivers.oracle import pool as pool_module
from tests.support.oracle_fakes import (
    SETTINGS,
    cancelled_in,
    cancelled_waiters,
    grow_old,
    opened,
    oracle_error,
    order_of_turns,
    waiting_commit,
    waiting_in_a_transaction,
    waiting_statement,
)


def closed_driver():
    return OracleDriver.from_settings("default", dict(SETTINGS), use_tz=True)


# ------------------------------------------------------------------ opening
async def test_the_first_connection_tells_what_the_wrapper_needs():
    # when
    async with opened() as (driver, world):
        data, stats = driver.server_data, driver.pool_stats()
    # then
    assert (data.version, data.uses_likec) == ((23, 26, 0, 0, 0), False)
    assert stats == PoolStats(in_use=0, idle=1, waiting=0)
    assert world.connections[0].setup == list(driver._config.session_sql)


async def test_a_server_that_refuses_the_like_of_django_needs_likec():
    # given
    context = opened()
    context.world.prepare = lambda raw: raw.fails.update(
        {
            "SELECT 1 FROM DUAL WHERE DUMMY LIKE TRANSLATE(:arg0 USING NCHAR_CS) ESCAPE TRANSLATE('\\' USING NCHAR_CS)": oracle_error(
                1425
            )
        }
    )
    # when
    async with context as (driver, _world):
        data = driver.server_data
    # then
    assert data.uses_likec is True


async def test_min_size_connections_are_opened_at_once():
    # when
    async with opened(min_size=3) as (driver, world):
        stats = driver.pool_stats()
    # then
    assert (stats.idle, len(world.connections)) == (3, 3)


async def test_thick_mode_is_refused(monkeypatch):
    # given
    monkeypatch.setattr("oracledb.is_thin_mode", lambda: False)
    # when / then
    with pytest.raises(ImproperlyConfigured, match="Thin mode"):
        await closed_driver().open()


async def test_a_failing_setup_closes_the_connection_and_leaves_the_driver_closed():
    # given
    context = opened()
    context.world.prepare = lambda raw: raw.fails.update(
        {"ALTER SESSION SET NLS_TERRITORY = 'AMERICA'": oracle_error(12705)}
    )
    # when / then
    with pytest.raises(Exception, match="ORA-12705"):
        await context.__aenter__()
    assert context.driver.pool_stats() == PoolStats(0, 0, 0)


# ------------------------------------------------------------------ the pool
async def test_the_connection_that_came_back_last_is_lent_first():
    # given
    async with opened(min_size=2) as (driver, world):
        # when
        async with driver.connection() as first:
            await first.execute("ONE", None)
        async with driver.connection() as second:
            await second.execute("TWO", None)
    # then
    assert world.connections[1].statements[:2] == ["ONE", "TWO"]


async def test_the_borrows_get_their_turn_in_the_order_of_asking():
    # given
    async with opened(max_size=1) as (driver, _world):
        # when
        order = await order_of_turns(driver, 6)
    # then
    assert order == [0, 1, 2, 3, 4, 5]


async def test_cancelled_waiters_give_their_turns_back():
    # given
    async with opened(max_size=1, timeout=1) as (driver, _world):
        # when
        await cancelled_waiters(driver, 5)
        async with driver.connection() as connection:
            await connection.execute("AFTER", None)
        stats = driver.pool_stats()
    # then
    assert stats == PoolStats(in_use=0, idle=1, waiting=0)


async def test_a_borrow_that_waits_too_long_raises():
    # given
    async with opened(max_size=1, timeout=0.01) as (driver, _world), driver.connection():
        # when / then
        with pytest.raises(OperationalError, match=r"timed out after 0\.01s"):
            async with driver.connection():
                pass


async def test_a_connection_that_was_idle_for_too_long_is_replaced():
    # given
    async with opened(max_idle=1) as (driver, world):
        grow_old(driver, 2)
        # when
        async with driver.connection() as connection:
            await connection.execute("NEW", None)
    # then
    assert world.connections[0].terminated is True
    assert world.connections[1].statements[0] == "NEW"


async def test_a_dead_idle_connection_is_found_by_the_health_check():
    # given
    async with opened(health_checks=True) as (driver, world):
        world.connections[0].fails["PING"] = oracle_error(3113)
        # when
        async with driver.connection() as connection:
            await connection.execute("NEW", None)
    # then
    assert world.connections[1].statements[0] == "NEW"


async def test_a_borrow_while_the_pool_closes_is_refused():
    # given
    async with opened() as (driver, _world):
        borrow = driver.connection()
        await driver.close()
        # when / then
        with pytest.raises(OperationalError, match="is closed"):
            await borrow.__aenter__()


async def test_closing_terminates_a_connection_that_is_not_given_back(monkeypatch):
    # given
    monkeypatch.setattr(pool_module, "_CLOSE_TIMEOUT", 0.01)
    async with opened() as (driver, world):
        borrow = driver.connection()
        await borrow.__aenter__()
        # when
        await driver.close()
        await borrow.__aexit__(None, None, None)
    # then
    assert world.connections[0].terminated is True


# ------------------------------------------------------------------ statements and transactions
async def test_placeholders_are_named_and_equal_values_share_one():
    # given
    async with opened() as (driver, world), driver.connection() as connection:
        # when
        await connection.execute("SELECT %s, %s, %s", [1, "a", 1])
    # then
    assert world.connections[0].sent[-2] == (
        "SELECT :arg0, :arg1, :arg0",
        {":arg0": 1, ":arg1": "a"},
    )


async def test_an_empty_batch_sends_nothing():
    # given
    async with opened() as (driver, world), driver.connection() as connection:
        # when
        result = await connection.execute_many("INSERT", [])
        sent = world.connections[0].statements
    # then
    assert (result.rowcount, sent) == (0, [])


async def test_a_stream_reads_its_rows_in_chunks():
    # given
    async with opened() as (driver, world), driver.connection() as connection:
        world.connections[0].rows = [(1,), (2,), (3,)]
        # when
        async with connection.stream("SELECT", None, 2) as chunks:
            first, second = await anext(chunks), await anext(chunks)
    # then
    assert (first, second) == ([(1,), (2,)], [(3,)])


async def test_a_transaction_switches_autocommit_off_and_on_again():
    # given
    async with opened() as (driver, world), driver.connection() as connection:
        raw = world.connections[0]
        before = raw.autocommit
        # when
        await connection.begin()
        inside = raw.autocommit
        await connection.savepoint("s1")
        await connection.release_savepoint("s1")
        await connection.commit()
        after, sent = raw.autocommit, raw.statements
    # then
    assert (before, inside, after) == (True, False, True)
    assert sent == ['SAVEPOINT "S1"', "COMMIT"]


async def test_a_commit_that_the_server_rolled_back_is_an_integrity_error_and_keeps_the_connection():
    # given
    async with opened() as (driver, world), driver.connection() as connection:
        raw = world.connections[0]
        raw.fails["COMMIT"] = oracle_error(
            2091, "transaction rolled back\nORA-02291: parent key not found"
        )
        await connection.begin()
        # when / then
        with pytest.raises(IntegrityError):
            await connection.commit()
        assert (raw.terminated, raw.autocommit) == (False, True)


async def test_another_error_of_a_commit_closes_the_connection():
    # given
    async with opened() as (driver, world), driver.connection() as connection:
        raw = world.connections[0]
        raw.fails["COMMIT"] = oracle_error(1555)
        await connection.begin()
        # when / then
        with pytest.raises(Exception, match="ORA-01555"):
            await connection.commit()
        assert raw.terminated is True


async def test_a_transaction_left_open_is_rolled_back_when_the_connection_goes_back():
    # given
    async with opened() as (driver, world):
        # when
        async with driver.connection() as connection:
            await connection.begin()
        raw, stats = world.connections[0], driver.pool_stats()
        sent, autocommit = raw.statements, raw.autocommit
    # then
    assert (sent, autocommit, stats.idle) == (["ROLLBACK"], True, 1)


async def test_a_connection_that_went_back_can_no_longer_be_used():
    # given
    async with opened() as (driver, _world):
        async with driver.connection() as connection:
            pass
        # when / then
        with pytest.raises(InterfaceError, match="returned to the pool"):
            await connection.execute("LATE", None)


# ------------------------------------------------------------------ cancels
async def test_a_cancelled_statement_whose_break_is_answered_keeps_the_connection():
    # given
    async with opened() as (driver, world):
        raw = world.connections[0]
        raw.waits.add("WAIT")
        # when
        outcome = await cancelled_in(driver, raw, waiting_statement, "WAIT")
        stats, terminated, sent = driver.pool_stats(), raw.terminated, raw.statements
    # then
    assert (outcome, terminated, stats.idle) == (asyncio.CancelledError, False, 1)
    assert sent == ["WAIT", "ROLLBACK"]


@pytest.mark.parametrize("times", [1, 2, 3])
async def test_a_cancelled_statement_that_the_server_does_not_answer_ends_and_closes_the_connection(
    times,
):
    # given
    async with opened() as (driver, world):
        raw = world.connections[0]
        raw.waits.add("WAIT")
        raw.answers_breaks = False
        # when
        outcome = await cancelled_in(driver, raw, waiting_statement, "WAIT", times)
        stats = driver.pool_stats()
    # then
    assert (outcome, raw.terminated) == (asyncio.CancelledError, True)
    assert stats == PoolStats(in_use=0, idle=0, waiting=0)


@pytest.mark.parametrize(
    ("call", "name"),
    [
        pytest.param(waiting_in_a_transaction, "WAIT", id="statement"),
        pytest.param(waiting_commit, "COMMIT", id="commit"),
    ],
)
async def test_a_cancel_inside_a_transaction_always_closes_the_connection(call, name):
    # given: the server answers the break
    async with opened() as (driver, world):
        raw = world.connections[0]
        raw.waits.add(name)
        # when
        outcome = await cancelled_in(driver, raw, call, name)
        sent = raw.statements
    # then
    assert (outcome, raw.terminated) == (asyncio.CancelledError, True)
    assert "ROLLBACK" not in sent


async def test_a_rollback_that_does_not_end_after_a_cancel_closes_the_connection():
    # given
    async with opened() as (driver, world):
        raw = world.connections[0]
        raw.waits |= {"WAIT", "ROLLBACK"}
        # when
        outcome = await cancelled_in(driver, raw, waiting_statement, "WAIT")
    # then
    assert (outcome, raw.terminated) == (asyncio.CancelledError, True)

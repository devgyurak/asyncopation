"""The Oracle driver without a server: its pool, its transactions, and what a cancel does (ADR-0024)."""

import oracledb
import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import (
    DatabaseError,
    IntegrityError,
    InterfaceError,
    NotSupportedError,
    OperationalError,
)

from asyncopation._django.oracle_params import BoundVar
from asyncopation.drivers.base import Capabilities, PoolStats
from asyncopation.drivers.oracle import OracleDriver
from asyncopation.drivers.oracle import pool as pool_module
from harness.catalog.models import Book
from tests.support.oracle_fakes import (
    SETTINGS,
    WITH_A_VALUE,
    OddError,
    abandoned,
    borrow_that_waits_for,
    calls_under_way,
    cancelled_in,
    cancelled_waiters,
    client_error,
    closed_during_the_health_check,
    closed_under_a_call,
    closing_beside,
    fail_the_rollback,
    grow_old,
    hang_the_rollback,
    opened,
    oracle_error,
    order_of_turns,
    refused_by_the_network,
    silent_server,
    wait_for_a_turn,
    waiting_after_a_commit,
    waiting_commit,
    waiting_in_a_transaction,
    waiting_query,
    waiting_statement,
)

LIKE_TEST = (
    "SELECT 1 FROM DUAL WHERE DUMMY LIKE TRANSLATE(:arg0 USING NCHAR_CS)"
    " ESCAPE TRANSLATE('\\' USING NCHAR_CS)"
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
    context.world.prepare = lambda raw: raw.fails.update({LIKE_TEST: oracle_error(1425)})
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


async def test_a_switch_to_thick_mode_after_the_configuration_is_refused(monkeypatch):
    # given
    driver = closed_driver()
    monkeypatch.setattr("oracledb.is_thin_mode", lambda: False)
    # when / then
    with pytest.raises(ImproperlyConfigured, match="Thin mode"):
        await driver.open()


async def test_a_server_that_says_nothing_ends_the_open_after_the_timeout_of_the_pool(monkeypatch):
    # given
    monkeypatch.setattr(oracledb, "connect_async", silent_server)
    settings = {**SETTINGS, "ASYNCOPATION": {"pool": {"timeout": 0.01}}}
    driver = OracleDriver.from_settings("default", settings, use_tz=True)
    # when / then
    with pytest.raises(OperationalError, match=r"timed out after 0\.01s"):
        await driver.open()


async def test_a_timeout_of_the_network_is_not_taken_for_the_one_of_the_pool(monkeypatch):
    # given
    monkeypatch.setattr(oracledb, "connect_async", refused_by_the_network)
    # when / then
    with pytest.raises(TimeoutError, match="ETIMEDOUT"):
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
    assert context.world.connections[0].terminated is True


async def test_a_connection_lost_while_opening_is_an_error_and_not_an_answer():
    # given
    context = opened()
    context.world.prepare = lambda raw: raw.fails.update({LIKE_TEST: oracle_error(3113)})
    # when / then
    with pytest.raises(DatabaseError, match="DPY-4011"):
        await context.__aenter__()
    assert context.world.connections[0].terminated is True


async def test_without_a_minimum_the_first_connection_is_logged_off():
    # when
    async with opened(min_size=0) as (driver, world):
        stats, raw = driver.pool_stats(), world.connections[0]
    # then
    assert (stats.idle, raw.statements, raw.terminated) == (0, ["LOGOFF"], True)


async def test_a_connection_commits_by_itself_and_keeps_twenty_statements():
    # when
    async with opened() as (_driver, world):
        raw = world.connections[0]
        autocommit = raw.autocommit
    # then
    assert (autocommit, raw.stmtcachesize) == (True, 20)


@pytest.mark.parametrize(
    ("version", "expected"), [("21.3.0.0.0", 1), ("23.26.0.0.0", True)], ids=["21", "23"]
)
async def test_a_boolean_is_a_number_before_23(version, expected):
    # given
    context = opened()
    context.world.version = version
    # when
    async with context as (driver, world), driver.connection() as connection:
        await connection.execute("SELECT %s", [True])
        sent = world.connections[0].sent[-1][1]
    # then
    assert sent == {":arg0": expected}
    assert type(sent[":arg0"]) is type(expected)


async def test_the_capabilities_are_those_the_executors_ask_for():
    # when
    async with opened() as (driver, _world):
        capabilities = driver.capabilities
    # then
    assert capabilities == Capabilities(
        server_version=(23, 26, 0, 0, 0),
        server_side_cursors=True,
        atomic_execute_many=False,
        rollback_discards_open_streams=False,
    )


async def test_the_driver_knows_its_lost_connections():
    # when
    async with opened() as (driver, _world):
        lost, other = (
            driver.is_disconnect(oracle_error(3113)),
            driver.is_disconnect(oracle_error(1)),
        )
    # then
    assert (lost, other) == (True, False)


async def test_what_the_server_told_is_forgotten_with_close():
    # given
    async with opened() as (driver, _world):
        # when
        await driver.close()
        # then
        with pytest.raises(RuntimeError, match="not open"):
            _ = driver.server_data
        with pytest.raises(RuntimeError, match="not open"):
            _ = driver.capabilities
        with pytest.raises(RuntimeError, match="not open"):
            driver.connection()


async def test_a_closed_driver_opens_again_and_asks_the_server_again():
    # given
    async with opened() as (driver, world):
        await driver.close()
        # when
        await driver.open()
        version = driver.capabilities.server_version
    # then
    assert (version, len(world.connections)) == ((23, 26, 0, 0, 0), 2)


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


async def test_a_borrow_passes_a_timeout_of_the_network_on(monkeypatch):
    # given
    async with opened() as (driver, _world):
        grow_old(driver, 10_000)
        # when / then: undone here, before `opened()` puts the real function back
        with monkeypatch.context() as patch:
            patch.setattr(oracledb, "connect_async", refused_by_the_network)
            with pytest.raises(TimeoutError, match="ETIMEDOUT"):
                async with driver.connection():
                    pass


async def test_an_error_of_python_in_the_health_check_is_raised():
    # given
    async with opened(health_checks=True) as (driver, world):
        world.connections[0].fails["PING"] = OddError("a bug")
        # when / then
        with pytest.raises(OddError):
            async with driver.connection():
                pass


async def test_a_borrow_whose_connection_does_not_open_in_time_raises():
    # given
    async with opened(timeout=0.02) as (driver, world):
        grow_old(driver, 10_000)
        world.lets_in.clear()
        # when / then
        with pytest.raises(OperationalError, match=r"timed out after 0\.02s"):
            async with driver.connection():
                pass
        stats = driver.pool_stats()
    # then
    assert stats == PoolStats(in_use=0, idle=0, waiting=0)


async def test_a_connection_that_is_being_opened_counts_as_in_use():
    # given
    async with opened(min_size=0, max_size=2) as (driver, world):
        world.lets_in.clear()
        # when
        waiting = await wait_for_a_turn(driver)
        await world.asked_again.wait()
        stats = driver.pool_stats()
        waiting.cancel()
    # then
    assert (stats.in_use, stats.idle) == (1, 0)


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


async def test_a_connection_that_python_oracledb_knows_is_dead_is_replaced():
    # given
    async with opened() as (driver, world):
        world.connections[0].healthy = False
        # when
        async with driver.connection() as connection:
            await connection.execute("NEW", None)
    # then
    assert world.connections[0].terminated is True
    assert world.connections[1].statements[0] == "NEW"


async def test_more_borrows_than_may_wait_are_refused_at_once():
    # given
    async with opened(max_size=1, max_waiting=1) as (driver, _world), driver.connection():
        waiting = await wait_for_a_turn(driver)
        # when / then
        with pytest.raises(OperationalError, match="max_waiting=1"):
            async with driver.connection():
                pass
        waiting.cancel()


@pytest.mark.parametrize("connect", [False, True], ids=["its turn", "the server"])
async def test_closing_ends_a_borrow_that_waits(connect):
    # given
    async with opened(max_size=1) as (driver, world):
        # when
        outcome = await borrow_that_waits_for(driver, world, connect=connect)
    # then
    assert type(outcome) is OperationalError
    assert "is closed" in str(outcome)
    assert world.connections[-1].terminated is True


async def test_a_connection_whose_health_check_ends_after_the_close_is_not_lent():
    # given
    async with opened(health_checks=True) as (driver, world):
        raw = world.connections[0]
        # when
        outcome = await closed_during_the_health_check(driver, raw)
    # then
    assert (type(outcome), raw.terminated) == (OperationalError, True)


async def test_closing_waits_for_a_borrowed_connection_and_does_not_keep_it():
    # given
    async with opened() as (driver, world):
        borrow = driver.connection()
        connection = await borrow.__aenter__()

        async def finish():
            result = await connection.fetch_all("LAST", None)
            await borrow.__aexit__(None, None, None)
            return result

        # when
        result = await closing_beside(driver, finish)
    # then
    assert (result, world.connections[0].terminated) == ([], True)


async def test_closing_logs_idle_connections_off_and_does_not_wait_for_one_that_hangs():
    # given
    async with opened(min_size=2) as (driver, world):
        world.connections[1].waits.add("LOGOFF")
        # when
        await driver.close()
    # then
    assert [world.connections[0].terminated, world.connections[1].terminated] == [True, True]
    assert world.connections[0].statements == ["LOGOFF"]
    assert calls_under_way(driver) == 0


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
        terminated = world.connections[0].terminated
        await borrow.__aexit__(None, None, None)
    # then
    assert terminated is True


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


async def test_a_query_without_rows_has_its_columns():
    # given
    async with opened() as (driver, _world), driver.connection() as connection:
        # when
        query = await connection.execute("SELECT n FROM t", None)
        statement = await connection.execute("DELETE", None)
    # then
    assert (query.columns, query.rows) == (("N",), [])
    assert (statement.columns, statement.rows) == (None, None)


async def test_the_values_of_returning_into_are_rows():
    # given
    key = BoundVar(Book._meta.pk)
    async with opened() as (driver, world), driver.connection() as connection:
        world.connections[0].returned = [7, 8]
        # when
        result = await connection.execute("UPDATE t SET n = %s RETURNING id INTO %s", [1, key])
    # then
    assert (result.rows, result.columns) == ([(7,), (8,)], None)


@pytest.mark.parametrize("call", list(WITH_A_VALUE.values()), ids=list(WITH_A_VALUE))
async def test_a_value_that_python_oracledb_refuses_is_an_error_of_django(call):
    # given
    async with opened() as (driver, world), driver.connection() as connection:
        world.connections[0].refuses = client_error("DPY-3002")
        # when / then
        with pytest.raises(NotSupportedError, match="DPY-3002"):
            await call(connection)


async def test_an_iterator_of_a_stream_that_is_used_too_late_raises_and_leaves_no_coroutine(
    recwarn,
):
    # given
    async with opened() as (driver, _world):
        async with driver.connection() as connection, connection.stream("Q", None, 1) as chunks:
            pass
        # when
        with pytest.raises(InterfaceError, match="returned to the pool"):
            await anext(chunks)
    # then
    assert len(recwarn) == 0  # "was never awaited"


async def test_a_savepoint_is_rolled_back_by_its_name():
    # given
    async with opened() as (driver, world), driver.connection() as connection:
        await connection.begin()
        # when
        await connection.rollback_to_savepoint("s1")
        sent = world.connections[0].statements
    # then
    assert sent == ['ROLLBACK TO SAVEPOINT "S1"']


async def test_an_ended_transaction_is_not_rolled_back_again_and_a_later_cancel_keeps_the_connection():
    # given
    async with opened(grace=5) as (driver, world):
        raw = world.connections[0]
        raw.waits.add("WAIT")
        # when
        cancelled, terminated = await cancelled_in(driver, raw, waiting_after_a_commit, "WAIT")
        sent = raw.statements[:3]
    # then
    assert (cancelled, terminated, sent) == (True, False, ["Q", "COMMIT", "WAIT"])


async def test_a_failed_rollback_closes_the_connection():
    # given
    async with opened() as (driver, world):
        raw = world.connections[0]
        raw.fails["ROLLBACK"] = oracle_error(1555)
        # when
        async with driver.connection() as connection:
            await connection.begin()
            with pytest.raises(DatabaseError, match="ORA-01555"):
                await connection.rollback()
        stats, terminated = driver.pool_stats(), raw.terminated
    # then
    assert (terminated, stats.idle) == (True, 0)


@pytest.mark.parametrize("spoil", [fail_the_rollback, hang_the_rollback], ids=["fails", "hangs"])
async def test_a_rollback_that_does_not_succeed_at_the_return_closes_the_connection(spoil):
    # given
    async with opened() as (driver, world):
        spoil(world.connections[0])
        # when
        async with driver.connection() as connection:
            await connection.begin()
            await connection.execute("Q", None)
        stats, terminated = driver.pool_stats(), world.connections[0].terminated
    # then
    assert (terminated, stats) == (True, PoolStats(in_use=0, idle=0, waiting=0))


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
    cursor = world.connections[0].cursors[-1]
    assert (cursor.arraysize, cursor.prefetchrows, cursor.closed) == (2, 3, True)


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


async def test_a_savepoint_of_a_returned_connection_cannot_be_released():
    # given
    async with opened() as (driver, _world):
        async with driver.connection() as connection:
            pass
        # when / then: nothing is sent, but it is used too late as with any other call
        with pytest.raises(InterfaceError, match="returned to the pool"):
            await connection.release_savepoint("s1")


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


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        pytest.param(oracle_error(1555), DatabaseError, id="of-the-server"),
        pytest.param(client_error("DPY-1001"), InterfaceError, id="of-the-library"),
    ],
)
async def test_another_error_of_a_commit_closes_the_connection(error, expected):
    # given
    async with opened() as (driver, world), driver.connection() as connection:
        raw = world.connections[0]
        raw.fails["COMMIT"] = error
        await connection.begin()
        # when / then
        with pytest.raises(expected) as raised:
            await connection.commit()
        assert type(raised.value) is expected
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


async def test_the_rows_before_a_failing_one_are_rolled_back_outside_a_transaction():
    # given
    async with opened() as (driver, world):
        raw = world.connections[0]
        raw.fails["INSERT"] = oracle_error(1)
        # when
        async with driver.connection() as connection:
            with pytest.raises(IntegrityError):
                await connection.execute_many("INSERT", [{"a": 1}, {"a": 1}])
        sent = raw.statements
    # then
    assert sent == ["INSERT", "ROLLBACK"]


async def test_a_lost_connection_is_closed_and_its_rollback_does_nothing():
    # given
    async with opened() as (driver, world):
        raw = world.connections[0]
        raw.fails["Q"] = oracle_error(3113)
        # when
        async with driver.connection() as connection:
            await connection.begin()
            with pytest.raises(DatabaseError, match="DPY-4011"):
                await connection.execute("Q", None)
            await connection.rollback()
        stats, terminated = driver.pool_stats(), raw.terminated
    # then
    assert (terminated, raw.statements, stats.idle) == (True, ["Q"], 0)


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
    async with opened(grace=5) as (driver, world):
        raw = world.connections[0]
        raw.waits.add("WAIT")
        # when
        cancelled, terminated = await cancelled_in(driver, raw, waiting_statement, "WAIT")
        stats, sent = driver.pool_stats(), raw.statements
    # then
    assert (cancelled, terminated, stats.idle) == (True, False, 1)
    assert sent == ["WAIT", "ROLLBACK", "SELECT :1 FROM DUAL"]


@pytest.mark.parametrize("unread", [1, 2])
async def test_a_cancel_that_leaves_an_answer_unread_closes_the_connection(unread):
    # given: python-oracledb waits for the values of RETURNING without sending a break when it is cancelled
    async with opened(grace=5) as (driver, world):
        raw = world.connections[0]
        raw.waits.add("Q")
        raw.unread = unread
        # when
        cancelled, terminated = await cancelled_in(driver, raw, waiting_query, "Q")
        sent = raw.statements
    # then: the rollback saw nothing wrong
    assert (cancelled, terminated) == (True, True)
    assert sent == ["Q", "ROLLBACK", "SELECT :1 FROM DUAL"]


async def test_a_call_whose_caller_is_closed_does_not_go_back_to_the_pool():
    # given
    async with opened() as (driver, world):
        raw = world.connections[0]
        raw.waits.add("WAIT")
        # when
        calls = await abandoned(driver, raw)
        stats, terminated = driver.pool_stats(), raw.terminated
    # then
    assert (calls, terminated, stats.idle) == (0, True, 0)


async def test_a_call_that_a_closed_transport_does_not_end_is_cancelled(monkeypatch):
    # given: with data left to send, asyncio keeps the socket of a closed transport
    async with opened() as (driver, world):
        raw = world.connections[0]
        raw.waits.add("WAIT")
        raw.answers_breaks = False
        monkeypatch.setattr(raw, "terminate", lambda: None)
        # when
        cancelled, _terminated = await cancelled_in(driver, raw, waiting_statement, "WAIT")
        calls = calls_under_way(driver)
    # then
    assert (cancelled, calls) == (True, 0)


async def test_a_call_that_is_under_way_when_the_driver_closes_ends_with_an_error(monkeypatch):
    # given: neither the borrower nor the closed transport ends it
    monkeypatch.setattr(pool_module, "_CLOSE_TIMEOUT", 0.01)
    async with opened() as (driver, world):
        raw = world.connections[0]
        raw.waits.add("WAIT")
        monkeypatch.setattr(raw, "terminate", lambda: None)
        # when
        outcome, calls = await closed_under_a_call(driver, raw)
    # then
    assert (type(outcome), calls) == (OperationalError, 0)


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
        cancelled, terminated = await cancelled_in(driver, raw, waiting_statement, "WAIT", times)
        stats = driver.pool_stats()
    # then
    assert (cancelled, terminated) == (True, True)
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
        cancelled, terminated = await cancelled_in(driver, raw, call, name)
        sent = raw.statements
    # then
    assert (cancelled, terminated) == (True, True)
    assert "ROLLBACK" not in sent


async def test_a_rollback_that_does_not_end_after_a_cancel_closes_the_connection():
    # given
    async with opened() as (driver, world):
        raw = world.connections[0]
        raw.waits |= {"WAIT", "ROLLBACK"}
        # when
        cancelled, terminated = await cancelled_in(driver, raw, waiting_statement, "WAIT")
    # then
    assert (cancelled, terminated) == (True, True)


async def test_an_answer_that_crossed_the_cancel_closes_the_connection():
    # given: the statement ended while it was cancelled, so what is on the wire is unknown
    async with opened() as (driver, world):
        raw = world.connections[0]
        raw.waits.add("Q")
        raw.crosses_breaks = True
        # when
        cancelled, terminated = await cancelled_in(driver, raw, waiting_query, "Q")
    # then
    assert (cancelled, terminated) == (True, True)


async def test_a_rollback_that_fails_after_a_cancel_closes_the_connection():
    # given
    async with opened() as (driver, world):
        raw = world.connections[0]
        raw.waits.add("WAIT")
        raw.fails["ROLLBACK"] = oracle_error(1555)
        # when
        cancelled, terminated = await cancelled_in(driver, raw, waiting_statement, "WAIT")
    # then
    assert (cancelled, terminated) == (True, True)

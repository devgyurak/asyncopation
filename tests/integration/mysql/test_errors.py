"""Django exception mapping on a real server."""

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, OperationalError, ProgrammingError

from asyncopation.drivers.base import PoolStats
from tests.support.mysql_contract_failures import (
    asyncmy_error,
    kill_in_transaction_then_query,
    savepoint_after_integrity_error,
    stream_after_kill,
    stream_error_then_rollback,
)
from tests.support.mysql_env import MYSQL_FAMILY, MYSQL_ONLY, build_my_driver, scratch_names
from tests.support.mysql_scenarios import error_of, kill_then_query
from tests.support.mysql_simulate import force_full_auth_without_cryptography

pytestmark = MYSQL_FAMILY


@pytest.mark.parametrize(
    ("sql", "params", "expected"),
    [
        pytest.param("INSERT INTO {t} (name) VALUES (%s)", ("dup",), IntegrityError, id="unique"),
        pytest.param("INSERT INTO {t} (name) VALUES (NULL)", None, IntegrityError, id="not-null"),
        pytest.param(
            "INSERT INTO {t} (name, qty) VALUES ('neg', -1)", None, IntegrityError, id="check"
        ),
        pytest.param(
            "SELECT CAST(1 AS UNSIGNED) - 2", None, IntegrityError, id="bigint-unsigned-range"
        ),
        pytest.param("SELECT * FROM no_such_table_xyz", None, ProgrammingError, id="no-table"),
        pytest.param("SELEC 1", None, ProgrammingError, id="syntax"),
    ],
)
async def test_server_errors_map_to_django_classes(driver, scratch, sql, params, expected):
    # given
    async with driver.connection() as conn:
        await conn.execute(f"INSERT INTO {scratch} (name) VALUES ('dup')", None)
        # when
        error = await error_of(conn.execute(sql.format(t=scratch), params))
    # then
    assert type(error) is expected


async def test_a_failed_statement_keeps_the_connection_usable(driver, scratch):
    # given
    async with driver.connection() as conn:
        await conn.execute(f"INSERT INTO {scratch} (name) VALUES ('dup')", None)
        await error_of(conn.execute(f"INSERT INTO {scratch} (name) VALUES ('dup')", None))
        # when
        rows = await conn.fetch_all("SELECT 1", None)
    # then
    assert rows == [(1,)]


@MYSQL_ONLY
async def test_a_missing_cryptography_package_is_an_improperly_configured_error(
    django_db_setup, monkeypatch
):
    # given
    force_full_auth_without_cryptography(monkeypatch)
    # when
    error = await error_of(build_my_driver().open())
    # then
    assert type(error) is ImproperlyConfigured
    assert "cryptography" in str(error)


# The cases below are the MySQL/MariaDB twins of tests/integration/drivers/test_postgresql_errors.py.
async def test_fetch_all_raises_the_mapped_exception_with_the_asyncmy_cause(driver):
    # given
    async with driver.connection() as conn:
        # when / then
        with pytest.raises(ProgrammingError) as caught:
            await conn.fetch_all("SELEC 1", None)
    assert type(caught.value) is ProgrammingError
    assert isinstance(caught.value.__cause__, asyncmy_error("ProgrammingError"))


async def test_the_error_of_a_killed_connection_is_a_disconnect(driver):
    # when
    outcome = await kill_then_query(driver)
    # then
    assert driver.is_disconnect(outcome.error) is True


async def test_a_connection_killed_inside_a_transaction_raises_a_django_operational_error(
    single_driver,
):
    # when
    outcome = await kill_in_transaction_then_query(single_driver)
    # then
    assert outcome.killed is True
    assert type(outcome.error) is OperationalError
    assert isinstance(outcome.error.__cause__, asyncmy_error("OperationalError"))


async def test_the_pool_replaces_a_connection_killed_inside_a_transaction(single_driver):
    # when
    outcome = await kill_in_transaction_then_query(single_driver)
    # then
    assert outcome.next_id != outcome.killed_id
    assert outcome.next_rows == [(1,)]
    assert outcome.final == PoolStats(in_use=0, idle=1, waiting=0)


async def test_savepoint_rollback_after_an_integrity_error_keeps_the_transaction_usable(
    driver, scratch
):
    # given
    async with driver.connection() as conn:
        # when
        error = await savepoint_after_integrity_error(conn, scratch)
    # then
    assert type(error) is IntegrityError
    assert await scratch_names(scratch) == ["a", "b"]


@pytest.mark.parametrize("transactional", [False, True], ids=["autocommit", "transaction"])
async def test_rollback_after_a_server_error_midway_through_a_stream_succeeds(
    single_driver, transactional
):
    # when
    outcome = await stream_error_then_rollback(single_driver, transactional=transactional)
    # then: the server's error (1242, a subquery returning more than one row) maps like Django's
    assert type(outcome.error) is OperationalError
    assert outcome.error.args[0] == 1242  # not a lost connection, which maps to the same class
    assert isinstance(outcome.error.__cause__, asyncmy_error("OperationalError"))
    assert outcome.rollback_error is None


async def test_a_connection_rolled_back_after_a_stream_error_in_a_transaction_stays_usable(
    single_driver,
):
    # when
    # outside a transaction the error ends the stream's body, so the connection is discarded
    # instead (ADR-0003 Decision 5): only the transaction case keeps it
    outcome = await stream_error_then_rollback(single_driver, transactional=True)
    # then
    assert outcome.reuse_error is None
    assert outcome.rows_after == [(1,)]


@pytest.mark.parametrize("transactional", [False, True], ids=["autocommit", "transaction"])
async def test_the_next_borrower_after_a_server_error_midway_through_a_stream_is_in_autocommit(
    single_driver, transactional
):
    # when
    outcome = await stream_error_then_rollback(single_driver, transactional=transactional)
    # then
    assert outcome.next_rows == [(1,)]
    assert outcome.next_autocommit == 1


async def test_a_buffered_stream_on_a_killed_connection_raises_a_django_operational_error(
    no_cursor_driver,
):
    # when
    outcome = await stream_after_kill(no_cursor_driver)
    # then
    assert outcome.killed is True
    assert type(outcome.error) is OperationalError


async def test_an_unbuffered_stream_on_a_killed_connection_raises_a_django_operational_error(
    driver,
):
    # when
    outcome = await stream_after_kill(driver)
    # then
    assert outcome.killed is True
    assert type(outcome.error) is OperationalError

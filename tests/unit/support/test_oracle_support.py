"""The helpers of the live tests on Oracle that rewrite or compare something."""

from contextlib import asynccontextmanager
from unittest import mock

import oracledb
import pytest
from django.db import DatabaseError

from tests.support import oracle_admin
from tests.support.transaction.live_sql import django_controls, error_class


@pytest.fixture
def administrator(monkeypatch):
    connection = mock.AsyncMock()
    connection.fetchone.return_value = (7,)

    @asynccontextmanager
    async def connected():
        yield connection

    monkeypatch.setattr(oracle_admin, "admin_connection", connected)
    return connection


async def test_the_administrator_s_placeholders_become_numbered(administrator):
    # when
    value = await oracle_admin.admin_scalar("SELECT a FROM t WHERE b = %s AND c LIKE %s", (1, "x%"))
    # then
    assert value == 7
    administrator.fetchone.assert_awaited_once_with(
        "SELECT a FROM t WHERE b = :1 AND c LIKE :2", [1, "x%"]
    )


async def test_a_text_without_parameters_goes_to_the_administrator_as_it_is(administrator):
    # when
    await oracle_admin.admin_scalar("SELECT a FROM t WHERE b LIKE '%s%'")
    # then
    administrator.fetchone.assert_awaited_once_with("SELECT a FROM t WHERE b LIKE '%s%'", [])


def test_a_release_that_django_only_logs_is_a_control_statement():
    # given
    log = [
        {"sql": 'SAVEPOINT "S12_X1"'},
        {"sql": "SELECT 1 FROM DUAL"},
        {"sql": '-- RELEASE SAVEPOINT "S12_X1" (faked)'},
    ]
    # when
    controls = django_controls(log)
    # then
    assert controls == ["SAVEPOINT sp1", "RELEASE SAVEPOINT sp1"]


@pytest.mark.parametrize(
    ("error", "name"),
    [
        (DatabaseError(), "DatabaseError"),
        (oracledb.DatabaseError(), "oracledb.DatabaseError"),
        (ValueError(), "ValueError"),
    ],
)
def test_an_error_of_the_driver_s_own_has_its_name_in_front(error, name):
    # when
    found = error_class(error)
    # then
    assert found == name

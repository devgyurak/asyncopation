"""Drift: what the asyncmy driver ported from Django's MySQL backend still equals Django's.

The compile wrapper's attributes are pinned by ``test_mysql_wrapper_drift.py``; this module covers
the pieces the driver reads: integrity codes, isolation levels, the server-data ``SELECT``, the
version parsing, ``quote_name``, the TIME decoder, ``get_connection_params`` and
``init_connection_state`` (ADR-0003 Validation, ADR-0007 Decision 5). It imports Django's real
``mysql.base`` (mysqlclient, no server) and skips without it, except where
``ASYNCOPATION_REQUIRE_MYSQLDB=1`` (``test_mysqldb_required.py``).
"""

import pytest

from tests.support.mysql_drift import SKIP_WITHOUT_MYSQLDB
from tests.support.mysql_driver_drift import compare_conn_kwargs
from tests.support.mysql_ports import (
    django_conversions_time_decoder_is_typecast_time,
    init_command_pair,
    isolation_levels,
    ported_integrity_codes,
    quote_pair,
    server_data_sql,
    typecast_time_is_djangos,
    upstream_integrity_codes,
    version_parse_pair,
    version_patterns,
)

pytestmark = SKIP_WITHOUT_MYSQLDB


def test_ported_isolation_levels_equal_djangos():
    # when
    ported, upstream = isolation_levels()
    # then
    assert ported == upstream


def test_ported_integrity_error_codes_equal_djangos():
    # when
    ported, upstream = ported_integrity_codes(), upstream_integrity_codes()
    # then
    assert ported == upstream


def test_the_server_version_pattern_equals_djangos():
    # when
    ported, upstream = version_patterns()
    # then
    assert ported == upstream


@pytest.mark.parametrize(
    "version",
    ["8.4.3", "5.7.44-log", "10.11.6-MariaDB", "5.5.5-10.11.6-MariaDB", "11.8.2-MariaDB-ubu"],
)
def test_the_parsed_server_version_equals_djangos_mysql_version(version):
    # when
    ported, upstream = version_parse_pair(version)
    # then
    assert ported == upstream


def test_the_server_data_select_equals_djangos_text():
    # when
    ported, upstream = server_data_sql()
    # then
    assert ported == upstream


@pytest.mark.parametrize("name", ["x", "`x`", "my table", "a`b", "select"])
def test_the_quote_port_equals_djangos_quote_name(name):
    # when
    ours, upstream = quote_pair(name)
    # then
    assert ours == upstream


def test_typecast_time_is_djangos_function():
    # when
    same = typecast_time_is_djangos()
    # then
    assert same is True


def test_the_time_decoder_of_the_shim_is_the_one_in_djangos_conversions():
    # when
    same = django_conversions_time_decoder_is_typecast_time()
    # then
    assert same is True


@pytest.mark.parametrize("sql_auto_is_null", [False, True])
@pytest.mark.parametrize("isolation_level", [None, "serializable", "read committed"])
def test_the_init_command_is_what_djangos_init_connection_state_runs(
    sql_auto_is_null, isolation_level
):
    # when
    djangos, ours = init_command_pair(
        sql_auto_is_null=sql_auto_is_null, isolation_level=isolation_level
    )
    # then
    assert ours == djangos


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"charset": "latin1"},
        {"isolation_level": "serializable"},
        {"connect_timeout": 5, "read_timeout": 3},
    ],
    ids=["default", "charset", "isolation", "timeouts"],
)
def test_connection_params_match_django(options):
    # when
    comparison = compare_conn_kwargs(options)
    # then
    assert comparison.differences() == {}

"""A ``DATABASES`` entry becomes the settings of the Oracle driver, or ``ImproperlyConfigured`` (ADR-0024)."""

import pytest
from django.core.exceptions import ImproperlyConfigured

from asyncopation._django.oracle_params import SESSION_SQL, SESSION_SQL_UTC
from asyncopation.drivers.oracle.settings import build_config
from tests.support.oracle_fakes import SETTINGS, session_sql_of_django

DSN = "(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=db)(PORT=1521))(CONNECT_DATA=(SID=FREE)))"


def config(use_tz=True, **changes):
    return build_config("default", {**SETTINGS, **changes}, use_tz=use_tz)


def test_the_address_and_the_login_are_those_of_django():
    # when
    result = config()
    # then
    assert result.conn_kwargs == {"user": "scott", "password": "tiger", "dsn": DSN}


def test_without_a_port_the_name_is_the_address():
    # when
    result = config(HOST="", PORT="", NAME="db:1521/FREEPDB1")
    # then
    assert result.conn_kwargs["dsn"] == "db:1521/FREEPDB1"


def test_thick_mode_is_refused(monkeypatch):
    # given
    monkeypatch.setattr("oracledb.is_thin_mode", lambda: False)
    # when / then
    with pytest.raises(ImproperlyConfigured, match="Thin mode"):
        config()


def test_another_minor_version_of_python_oracledb_is_refused(monkeypatch):
    # given
    monkeypatch.setattr("oracledb.__version__", "26.3.0")
    # when / then
    with pytest.raises(ImproperlyConfigured, match=r"26\.3\.0 is installed"):
        config()


def test_the_password_is_not_in_the_text_of_the_configuration():
    # when
    text = repr(config())
    # then
    assert "tiger" not in text


def test_options_go_to_the_connection_but_for_those_of_django():
    # when
    result = config(OPTIONS={"tcp_connect_timeout": 3, "use_returning_into": True, "pool": True})
    # then
    assert result.conn_kwargs["tcp_connect_timeout"] == 3
    assert result.conn_kwargs.keys() == {"user", "password", "dsn", "tcp_connect_timeout"}


@pytest.mark.parametrize(
    ("options", "message"),
    [
        pytest.param({"use_returning_into": False}, "use_returning_into", id="returning"),
        pytest.param({"threaded": True}, "threaded", id="unknown"),
        pytest.param({"pool_alias": "p"}, "pool_alias", id="pool of python-oracledb"),
        pytest.param({"on_connect_callback": print}, "on_connect_callback", id="callback"),
        pytest.param({"user": "x"}, "user", id="login"),
        pytest.param({"password": "x"}, "password", id="password"),
        pytest.param({"dsn": "x"}, "dsn", id="address"),
        pytest.param({"conn_class": object}, "conn_class", id="class"),
        pytest.param({"operation_callback": print}, "operation_callback", id="callback 2"),
        pytest.param({"round_trip_callback": print}, "round_trip_callback", id="callback 3"),
        pytest.param({"params": object()}, "params", id="object with callbacks"),
        pytest.param({"extra_auth_params": {}}, "extra_auth_params", id="token plugin"),
        pytest.param({"access_token": lambda refresh: "x"}, "access_token", id="token function"),
    ],
)
def test_options_we_cannot_honour_are_refused_by_name(options, message):
    # when / then
    with pytest.raises(ImproperlyConfigured, match=message):
        config(OPTIONS=options)


def test_a_token_that_is_text_is_passed_on():
    # when
    result = config(OPTIONS={"access_token": "token"})
    # then
    assert result.conn_kwargs["access_token"] == "token"


@pytest.mark.parametrize(
    ("use_tz", "expected"), [(True, SESSION_SQL_UTC), (False, SESSION_SQL)], ids=["on", "off"]
)
def test_the_session_is_in_utc_only_with_use_tz(use_tz, expected):
    # when
    result = config(use_tz=use_tz)
    # then
    assert result.session_sql == expected


@pytest.mark.parametrize("use_tz", [True, False], ids=["on", "off"])
def test_the_session_is_set_up_with_the_statements_of_django(settings, use_tz):
    # given
    settings.USE_TZ = use_tz
    # when
    expected = session_sql_of_django()
    # then
    assert config(use_tz=use_tz).session_sql == expected


def test_a_time_zone_without_use_tz_is_refused_as_django_refuses_it():
    # when / then
    with pytest.raises(ImproperlyConfigured, match="cannot set TIME_ZONE because USE_TZ is False"):
        config(use_tz=False, TIME_ZONE="Asia/Seoul")


def test_the_pool_has_the_defaults_of_the_other_drivers():
    # when
    result = config()
    # then
    assert (result.min_size, result.max_size, result.acquire_timeout) == (1, 10, 30.0)
    assert (result.max_waiting, result.max_idle, result.health_checks) == (0, 3600.0, False)


def test_the_pool_is_set_beside_options():
    # when
    result = config(ASYNCOPATION={"pool": {"max_size": 3, "timeout": 2}}, CONN_HEALTH_CHECKS=True)
    # then
    assert (result.max_size, result.acquire_timeout, result.health_checks) == (3, 2.0, True)


@pytest.mark.parametrize(
    "option",
    [
        pytest.param({"kill_on_cancel": True}, id="option of the MySQL driver"),
        pytest.param([], id="no mapping"),
        pytest.param({"pool": {"max_size": 0}}, id="no connection"),
        pytest.param({"pool": {"max_size": True}}, id="bool"),
        pytest.param({"pool": {"min_size": 3, "max_size": 2}}, id="more than the maximum"),
        pytest.param({"pool": {"size": 2}}, id="unknown"),
    ],
)
def test_a_wrong_pool_is_refused(option):
    # when / then
    with pytest.raises(ImproperlyConfigured, match="ASYNCOPATION"):
        config(ASYNCOPATION=option)

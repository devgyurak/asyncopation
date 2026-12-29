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


def test_a_password_function_and_an_engine_key_are_accepted_in_asyncopation():
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    # when
    result = config(
        PASSWORD="from-settings",
        ASYNCOPATION={"password": function, "engine": "django.db.backends.oracle"},
    )
    # then
    assert result.password_function is function
    assert "password" not in result.conn_kwargs


def test_options_access_token_beside_the_password_function_is_refused():
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    # when / then
    with pytest.raises(ImproperlyConfigured, match="access_token"):
        config(OPTIONS={"access_token": "token"}, ASYNCOPATION={"password": function})


def test_an_engine_key_alone_is_accepted_on_oracle():
    # when
    result = config(
        PASSWORD="from-settings",
        ASYNCOPATION={"engine": "django.db.backends.oracle"},
    )
    # then
    assert result.password_function is None
    assert result.conn_kwargs["password"] == "from-settings"


@pytest.mark.parametrize(
    "option",
    [
        pytest.param({"password": "pw"}, id="dotted-path"),
        pytest.param({"password": lambda alias: "pw"}, id="sync-function"),
        pytest.param({"unknown": 1}, id="unknown"),
        pytest.param(["password"], id="not-a-mapping"),
    ],
)
def test_invalid_asyncopation_options_on_oracle_are_refused(option):
    # when / then
    with pytest.raises(ImproperlyConfigured, match="ASYNCOPATION"):
        config(ASYNCOPATION=option)


def test_a_name_with_embedded_credentials_is_refused_with_a_password_function():
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    # when / then
    with pytest.raises(ImproperlyConfigured, match="credentials") as caught:
        config(
            NAME="scott/old_password@db:1521/FREEPDB1",
            PORT="",
            ASYNCOPATION={"password": function},
        )
    assert "old_password" not in str(caught.value)
    assert "FREEPDB1" not in str(caught.value)


def test_a_name_with_a_user_and_password_without_at_is_refused_without_a_user():
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    # when / then
    with pytest.raises(ImproperlyConfigured, match="credentials") as caught:
        config(USER="", NAME="scott/tiger", PORT="", ASYNCOPATION={"password": function})
    assert "tiger" not in str(caught.value)
    assert "host:1521/service" in str(caught.value)


def test_a_valid_host_and_service_without_a_port_is_accepted_with_a_password_function():
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    # when
    result = config(
        USER="app",
        NAME="dbhost.example.com/orclpdb1",
        PORT="",
        ASYNCOPATION={"password": function},
    )
    # then
    assert result.conn_kwargs["dsn"] == "dbhost.example.com/orclpdb1"
    assert result.password_function is function


@pytest.mark.parametrize("name", ["(u)/test_pw@db", "(u)/test_pw@db()"])
def test_a_credential_like_parenthesized_string_is_refused_without_echo_with_a_password_function(
    name,
):
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    # when / then
    with pytest.raises(ImproperlyConfigured, match="connect descriptor") as caught:
        config(NAME=name, PORT="", ASYNCOPATION={"password": function})
    assert "test_pw" not in str(caught.value)


@pytest.mark.parametrize(
    ("name", "secret"),
    [
        ("user[proxy]/password", "proxy"),
        ("dbhost:1521/service", "dbhost"),
        ("dbhost/service", "dbhost"),
        (
            "(DESCRIPTION=(ADDRESS=(PROTOCOL=TCPS)(HOST=db)(PORT=1521))"
            "(CONNECT_DATA=(SERVICE_NAME=svc))"
            "(SECURITY=(WALLET_LOCATION=(SOURCE=(METHOD=FILE)"
            "(METHOD_DATA=(DIRECTORY=/wallet@bundle))))))",
            "bundle",
        ),
    ],
)
def test_embedded_credentials_without_a_user_are_refused(name, secret):
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    # when / then
    with pytest.raises(ImproperlyConfigured, match="credentials") as caught:
        config(USER="", NAME=name, PORT="", ASYNCOPATION={"password": function})
    assert secret not in str(caught.value)


@pytest.mark.parametrize("name", ["//dbhost:1521/service", "FREE"])
def test_a_plain_address_without_a_user_is_refused_for_a_password_function(name):
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    # when / then
    with pytest.raises(ImproperlyConfigured, match="USER"):
        config(USER="", NAME=name, PORT="", ASYNCOPATION={"password": function})


def test_a_malformed_credential_descriptor_is_refused_without_echo():
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    # when / then
    with pytest.raises(ImproperlyConfigured, match="connect descriptor") as caught:
        config(
            NAME="(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=db)(PORT=1521)))/user/secret_pw@host",
            PORT="",
            ASYNCOPATION={"password": function},
        )
    assert "secret_pw" not in str(caught.value)


def test_a_credential_name_wrapped_by_a_port_is_refused():
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    # when / then
    with pytest.raises(ImproperlyConfigured, match="credentials") as caught:
        config(
            NAME="scott/secret_pw@db:1521/FREEPDB1",
            PORT="1521",
            ASYNCOPATION={"password": function},
        )
    assert "secret_pw" not in str(caught.value)


def test_options_password_is_ignored_beside_the_password_function():
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    # when
    result = config(OPTIONS={"password": "from-options"}, ASYNCOPATION={"password": function})
    # then
    assert result.password_function is function
    assert "password" not in result.conn_kwargs


def test_no_name_with_connection_options_is_accepted_with_a_password_function():
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    # when
    result = config(
        NAME=None,
        PORT="",
        OPTIONS={"host": "db", "service_name": "svc"},
        ASYNCOPATION={"password": function},
    )
    # then
    assert result.conn_kwargs["dsn"] is None
    assert result.conn_kwargs["host"] == "db"
    assert result.conn_kwargs["service_name"] == "svc"


def test_a_descriptor_with_an_at_in_a_value_is_accepted_with_a_password_function():
    # given
    from tests.support.passwords import RecordingPassword

    descriptor = (
        "(DESCRIPTION=(ADDRESS=(PROTOCOL=TCPS)(HOST=db)(PORT=1521))"
        "(CONNECT_DATA=(SERVICE_NAME=svc))"
        "(SECURITY=(WALLET_LOCATION=(SOURCE=(METHOD=FILE)"
        "(METHOD_DATA=(DIRECTORY=/wallet@bundle))))))"
    )
    function = RecordingPassword("pw")
    # when
    result = config(NAME=descriptor, PORT="", ASYNCOPATION={"password": function})
    # then
    assert result.conn_kwargs["dsn"] == descriptor
    assert result.password_function is function


def test_an_ambiguous_slash_address_with_at_is_refused_as_credentials_without_echo():
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    # when / then
    with pytest.raises(ImproperlyConfigured, match="credentials") as caught:
        config(
            USER="app",
            NAME="user/SECRET?a=b@host/svc",
            PORT="",
            ASYNCOPATION={"password": function},
        )
    assert "SECRET" not in str(caught.value)
    assert "host/svc" not in str(caught.value)


def test_an_ambiguous_slash_address_with_at_and_a_later_scheme_is_refused_without_echo():
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    # when / then
    with pytest.raises(ImproperlyConfigured, match="credentials") as caught:
        config(
            USER="app",
            NAME="user/SECRET?a=b@tcps://h/s",
            PORT="",
            ASYNCOPATION={"password": function},
        )
    assert "SECRET" not in str(caught.value)
    assert "tcps://h/s" not in str(caught.value)


def test_a_valid_url_address_with_at_in_a_value_is_accepted_with_a_password_function():
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    name = 'tcps://h/s?ssl_server_cert_dn="CN=a@b"'
    # when
    result = config(USER="app", NAME=name, PORT="", ASYNCOPATION={"password": function})
    # then
    assert result.conn_kwargs["dsn"] == name
    assert result.password_function is function


@pytest.mark.parametrize("name", ["tcps://user:secretpw@h/s", "//user:secretpw@h/s"])
def test_a_url_with_userinfo_is_refused_without_echo(name):
    # given
    from tests.support.passwords import RecordingPassword

    function = RecordingPassword("pw")
    # when / then
    with pytest.raises(ImproperlyConfigured, match="credentials") as caught:
        config(USER="app", NAME=name, PORT="", ASYNCOPATION={"password": function})
    assert "secretpw" not in str(caught.value)
    assert "h/s" not in str(caught.value)

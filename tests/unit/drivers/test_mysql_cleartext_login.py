"""Logins that send the password as clear text (`mysql_clear_password`, AWS IAM authentication): only over
TLS that verifies the server."""

import ssl

import pytest

from tests.support.mysql_cleartext_server import (
    PASSWORD,
    cleartext_server,
    context_for,
    login,
)
from tests.support.mysql_driver_drift import my_config


async def test_a_cleartext_login_works_over_tls_that_verifies_the_server(tmp_path):
    # given
    async with cleartext_server(tmp_path) as server:
        # when
        error = await login(server, {"ssl": {"ca": server.ca}})
    # then
    assert error is None
    assert server.passwords == [f"{PASSWORD}\0".encode()]


async def test_a_cleartext_login_works_with_an_ssl_context_that_verifies_the_server(tmp_path):
    # given
    async with cleartext_server(tmp_path) as server:
        # when
        error = await login(server, {"ssl": context_for(server.ca)})
    # then
    assert error is None
    assert server.passwords == [f"{PASSWORD}\0".encode()]


@pytest.mark.parametrize(
    "options",
    [{}, {"ssl": {"verify_mode": False}}],
    ids=["no-tls", "tls-without-verifying"],
)
async def test_the_password_is_not_sent_as_clear_text_to_an_unverified_server(tmp_path, options):
    # given
    async with cleartext_server(tmp_path) as server:
        # when
        error = await login(server, options)
    # then
    assert error.args[0] == 2059
    assert server.passwords == []


async def test_the_password_is_not_sent_as_clear_text_without_the_host_name_check(tmp_path):
    # given: any certificate of the CA would do, also one of another server
    async with cleartext_server(tmp_path) as server:
        # when
        error = await login(server, {"ssl": {"ca": server.ca, "check_hostname": False}})
    # then
    assert error.args[0] == 2059
    assert server.passwords == []


@pytest.mark.parametrize(
    ("tls", "allowed"),
    [
        (True, True),
        ({}, True),
        ({"verify_mode": True}, True),
        ({"verify_mode": "REQUIRED"}, True),
        ({"verify_mode": ssl.CERT_REQUIRED, "check_hostname": True}, True),
        (None, False),
        (False, False),
        ({"verify_mode": 0}, False),
        ({"verify_mode": "none"}, False),
        ({"verify_mode": "no"}, False),
        ({"verify_mode": "unknown"}, False),
        ({"verify_mode": ssl.CERT_NONE}, False),
        ({"check_hostname": False}, False),
        (ssl.create_default_context(), True),
        (ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER), False),
        ("ca.pem", False),
    ],
)
def test_cleartext_logins_are_allowed_only_if_ssl_verifies_certificate_and_host_name(tls, allowed):
    # when
    kwargs = my_config({"ssl": tls}).conn_kwargs
    # then
    assert kwargs["enable_cleartext_plugin"] is allowed


def test_an_explicit_option_wins():
    # when
    kwargs = my_config({"ssl": {}, "enable_cleartext_plugin": False}).conn_kwargs
    # then
    assert kwargs["enable_cleartext_plugin"] is False

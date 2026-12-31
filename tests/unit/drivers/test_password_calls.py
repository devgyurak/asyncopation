"""What ends a call of the password function, and that its result is in no report (ADR-0027 Decisions 5, 6 and 9)."""

import asyncio

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import OperationalError

from asyncopation.drivers.passwords import (
    PasswordFunction,
    is_password_error,
    password_error_summary,
)
from tests.support.oracle_fakes import SETTINGS as ORACLE_SETTINGS
from tests.support.password_calls import (
    KeepsItsTraceback,
    PermissiveError,
    SlowToNotice,
    SwallowingPassword,
    borrow_closed_during_a_call,
    cause_under_an_outer_deadline,
    outcome_of_a_call,
    outcome_of_a_cancelled_call,
    pool_closed_during_a_call,
    report_of_a_failed_login,
    report_of_a_refused_mysql_login,
    report_of_a_refused_oracle_login,
    report_of_refused_pool_sizes,
    result_after_stop,
    stopped_call,
    traced,
)
from tests.support.passwords import RecordingPassword

SWALLOWED = [
    pytest.param(None, id="returns-a-password"),
    pytest.param(ValueError("cleanup failed"), id="raises-its-own-error"),
]


@pytest.mark.parametrize("error", SWALLOWED)
async def test_a_function_that_catches_its_timeout_still_timed_out(error):
    # given
    function = SwallowingPassword(error)
    password = PasswordFunction("default", function, timeout=0.01)
    # when
    outcome = await outcome_of_a_call(password)
    # then
    assert function.swallowed is True
    assert isinstance(outcome, TimeoutError)
    assert "0.01 seconds" in str(outcome)
    assert password.last_error is outcome


@pytest.mark.parametrize("error", SWALLOWED)
async def test_a_function_that_catches_the_cancel_of_its_caller_does_not_undo_it(error):
    # given
    function = SwallowingPassword(error)
    # when
    outcome = await outcome_of_a_cancelled_call(function)
    # then
    assert function.swallowed is True
    assert isinstance(outcome, asyncio.CancelledError)


@pytest.mark.parametrize("error", SWALLOWED)
async def test_an_outer_deadline_names_the_call_that_it_ended(error):
    # when
    cause = await cause_under_an_outer_deadline(SwallowingPassword(error))
    # then
    assert isinstance(cause, TimeoutError)
    assert "SwallowingPassword" in str(cause)


async def test_a_password_that_comes_after_the_deadline_is_refused_before_the_loop_has_noticed():
    # given
    password = PasswordFunction("default", SlowToNotice(), timeout=0.01)
    # when
    outcome = await outcome_of_a_call(password)
    # then
    assert isinstance(outcome, TimeoutError)


async def test_a_password_that_comes_as_the_pool_closes_is_refused():
    # when
    outcome = await result_after_stop()
    # then
    assert isinstance(outcome, OperationalError)
    assert "is closed" in str(outcome)


async def test_a_cancellation_of_the_functions_own_making_is_named_only_by_its_class_in_logs():
    # given
    function = SwallowingPassword(asyncio.CancelledError("provider-secret"))
    # when
    outcome = await outcome_of_a_cancelled_call(function)
    # then
    assert isinstance(outcome, asyncio.CancelledError)
    assert password_error_summary(outcome) == "the password function failed with CancelledError"


async def test_a_stored_error_that_keeps_its_traceback_loses_it_all_the_same():
    # given
    function = RecordingPassword("pw")
    function.error = KeepsItsTraceback("provider failed")
    password = PasswordFunction("default", function, timeout=1.0)
    # when
    outcome = await outcome_of_a_call(password)
    # then
    assert outcome is function.error
    assert function.error.__traceback__ is None


async def test_stop_ends_the_call_under_way_and_refuses_the_next():
    # given
    function = RecordingPassword("pw")
    function.hang = True
    # when
    outcome = await stopped_call(function)
    # then
    assert "is closed" in str(outcome.carried)
    assert "is closed" in str(outcome.refused)
    assert (outcome.calls, outcome.cancelled) == (1, True)
    assert outcome.last_error is None


@pytest.mark.parametrize("failed_startup", [False, True], ids=["close", "failed-startup"])
async def test_no_worker_of_the_pool_outlives_its_close_while_the_function_hangs(failed_startup):
    # given
    function = RecordingPassword("pw")
    function.hang = True
    # when
    closed = await pool_closed_during_a_call(function, failed_startup=failed_startup)
    # then: psycopg_pool waits five seconds for a worker, and then leaves it running
    assert closed.tasks_left == []
    assert closed.seconds < 2.0
    assert function.returned == []


@pytest.mark.parametrize("kind", ["mysql", "oracle"])
async def test_closing_ends_a_borrow_that_waits_for_the_password(kind):
    # when
    closed = await borrow_closed_during_a_call(kind)
    # then
    assert closed.seconds < 2.0
    assert isinstance(closed.error, OperationalError)
    assert "is closed" in str(closed.error)
    assert closed.logins == 0


async def test_the_stored_error_keeps_no_frames_in_an_error_among_its_arguments():
    # given
    function = RecordingPassword("pw")
    inner = traced(ValueError("inner"))
    function.error = RuntimeError("provider failed", inner)
    password = PasswordFunction("default", function, timeout=1.0)
    # when
    outcome = await outcome_of_a_call(password)
    # then
    assert outcome is function.error
    assert inner.__traceback__ is None


def test_an_error_with_an_answer_for_every_attribute_is_no_password_error():
    # given
    error = PermissiveError("project error")
    # when / then
    assert is_password_error(error) is False
    assert password_error_summary(error) is None


@pytest.mark.parametrize(
    "settings",
    [
        pytest.param({"ASYNCOPATION": {"password": RecordingPassword("se-cret")}}, id="function"),
        pytest.param({"PASSWORD": "se-cret"}, id="setting"),
    ],
)
async def test_the_report_of_a_refused_oracle_login_does_not_show_the_password(settings):
    # when
    report = await report_of_a_refused_oracle_login({**ORACLE_SETTINGS, **settings})
    # then
    assert "login refused" in report
    assert "closed by the server" in report
    assert "se-cret" not in report


@pytest.mark.parametrize("end", ["refused", "deadline"])
@pytest.mark.parametrize(
    "settings",
    [
        pytest.param({"ASYNCOPATION": {"password": RecordingPassword("se-cret")}}, id="function"),
        pytest.param({"PASSWORD": "se-cret"}, id="setting"),
    ],
)
@pytest.mark.parametrize(
    ("kind", "how"),
    [
        ("postgresql", "first"),
        ("postgresql", "connection-class"),
        ("mysql", "first"),
        ("mysql", "pool"),
        ("oracle", "first"),
    ],
)
async def test_the_report_of_a_failed_login_does_not_show_the_password(kind, how, settings, end):
    # when
    report = await report_of_a_failed_login(kind, how, settings, end)
    # then
    assert "driver.py" in report
    assert "se-cret" not in report


async def test_the_report_of_refused_pool_sizes_does_not_show_the_password():
    # when
    report = await report_of_refused_pool_sizes({"PASSWORD": "se-cret"})
    # then
    assert "max_size must be greater or equal than min_size" in report
    assert "se-cret" not in report


@pytest.mark.parametrize("where", ["first-connection", "borrow", "borrow-that-times-out"])
async def test_the_report_of_a_refused_mysql_login_does_not_show_the_password(where):
    # when
    report = await report_of_a_refused_mysql_login(where)
    # then: the packet of asyncmy's `auth.py` was the password
    assert "sha256_password_auth" in report
    assert "se-cret" not in report


@pytest.mark.parametrize(
    "name",
    [
        "config-file:///etc/db@config.json",
        "config-file:///etc/db.json",
        "ldap://host/service",
        "LDAPS://host/service",
        "other://host/service",
    ],
)
def test_an_oracle_address_with_a_protocol_hook_is_refused_without_calling_it(name, monkeypatch):
    # given
    from asyncopation.drivers.oracle.settings import build_config

    parsed: list[str] = []
    monkeypatch.setattr(
        "oracledb.ConnectParams.parse_connect_string", lambda self, text: parsed.append(text)
    )
    settings = {
        **ORACLE_SETTINGS,
        "HOST": "",
        "PORT": "",
        "NAME": name,
        "ASYNCOPATION": {"password": RecordingPassword("pw")},
    }
    # when / then
    with pytest.raises(ImproperlyConfigured, match=r"must (not contain credentials|be an address)"):
        build_config("default", settings, use_tz=True)
    assert parsed == []

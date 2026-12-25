"""The e2e server helpers: the diagnostic-line parser, the unhealthy-start cleanup and the per-run
MySQL/MariaDB user names and grants."""

import pytest

from tests.support.e2e_server import (
    grant_on_database_sql,
    new_e2e_user,
    server_with_log,
    stale_e2e_users,
    unhealthy_server_outcome,
)


def test_sessions_around_shutdown_reads_the_diag_line(tmp_path):
    # given
    log = "x\nASYNCOPATION_DIAG sessions before-close=3 after-shutdown=0\ny\n"
    server = server_with_log(tmp_path, log)
    # when
    sessions = server.sessions_around_shutdown()
    # then
    assert sessions == (3, 0)


def test_sessions_around_shutdown_fails_when_the_server_printed_no_diag_line(tmp_path):
    # given
    server = server_with_log(tmp_path, "Application startup complete\n")
    # when / then
    with pytest.raises(AssertionError, match="no ASYNCOPATION_DIAG line"):
        server.sessions_around_shutdown()


def test_sessions_around_shutdown_accepts_a_failed_count_of_minus_one(tmp_path):
    # given
    log = "ASYNCOPATION_DIAG sessions before-close=-1 after-shutdown=-1"
    server = server_with_log(tmp_path, log)
    # when
    sessions = server.sessions_around_shutdown()
    # then
    assert sessions == (-1, -1)


def test_a_server_that_never_gets_healthy_is_killed_and_waited_for(tmp_path):
    # when
    proc = unhealthy_server_outcome(tmp_path)
    # then
    assert proc.killed is True
    assert proc.waited is True


def test_a_new_e2e_user_carries_its_creation_time_and_fits_mysqls_limit():
    # when
    user = new_e2e_user(now=1_764_547_200.7)
    # then
    assert user.startswith("e2e_1764547200_")
    assert len(user) <= 32


@pytest.mark.parametrize(
    ("user", "stale"),
    [
        pytest.param("e2e_1764540000_0123456789", True, id="older-than-an-hour"),
        pytest.param("e2e_1764547000_0123456789", False, id="recent"),
        pytest.param("e2e_notanepoch_0123456789", False, id="foreign-name"),
        pytest.param("e2e_1764540000", False, id="no-suffix"),
        pytest.param("asyncopation", False, id="not-an-e2e-user"),
    ],
)
def test_only_e2e_users_older_than_the_stale_age_are_swept(user, stale):
    # when
    found = stale_e2e_users([user], now=1_764_547_200)
    # then
    assert (found == [user]) is stale


@pytest.mark.parametrize(
    ("db_name", "granted_on"),
    [
        pytest.param("test_db", r"`test\_db`", id="underscore"),
        pytest.param("test_a%b", r"`test\_a\%b`", id="percent-inside"),
        pytest.param("test_100%", r"`test\_100\%`", id="percent-last"),
        pytest.param("te`st", "`te``st`", id="backtick"),
        pytest.param("a\\b", r"`a\\b`", id="backslash"),
    ],
)
def test_the_e2e_user_is_granted_exactly_the_test_database(db_name, granted_on):
    # when: MySQLdb formats the statement with its one parameter, the quoted user
    sql = grant_on_database_sql(db_name) % ("'e2e_user'",)
    # then: no wildcard is left in the database name
    assert sql == f"GRANT ALL PRIVILEGES ON {granted_on}.* TO 'e2e_user'@'%'"

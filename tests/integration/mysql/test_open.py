"""`open()` failures surface immediately as Django's exception classes and leave nothing behind."""

import pytest
from django.db import OperationalError

from asyncopation.drivers.base import PoolStats
from tests.support.mysql_contract_failures import (
    TMP_LOGIN_PREFIX,
    asyncmy_error,
    borrow_after_account_locked,
    pool_stats_while_a_connection_opens,
    reopen_after_password_change,
)
from tests.support.mysql_env import MYSQL_FAMILY
from tests.support.mysql_scenarios import compare_open_failure

pytestmark = MYSQL_FAMILY

BAD_SETTINGS = [
    pytest.param({}, {"NAME": "no_such_database_xyz"}, id="unknown-database"),
    pytest.param({}, {"HOST": "127.0.0.1", "PORT": 1}, id="refused-port"),
    pytest.param({}, {"PASSWORD": "definitely-wrong"}, id="bad-credentials"),
    pytest.param(
        {"init_command": "SET @@asyncopation_no_such_variable = 1"}, {}, id="failing-init-command"
    ),
]


@pytest.mark.parametrize(("options", "overrides"), BAD_SETTINGS)
async def test_a_failed_open_raises_djangos_class_at_once(readonly_db, options, overrides):
    # when
    result = await compare_open_failure(options=options, overrides=overrides)
    # then
    assert result.sync_error is not None
    assert type(result.async_failure.error) is type(result.sync_error)
    assert result.async_failure.elapsed < 5


@pytest.mark.parametrize(("options", "overrides"), BAD_SETTINGS)
async def test_a_failed_open_leaves_nothing_behind(readonly_db, options, overrides):
    # when
    failure = (await compare_open_failure(options=options, overrides=overrides)).async_failure
    # then
    assert failure.stats == PoolStats(in_use=0, idle=0, waiting=0)
    assert type(failure.capabilities_error) is RuntimeError
    assert type(failure.server_data_error) is RuntimeError
    assert type(failure.connection_error) is RuntimeError


# The cases below are the MySQL/MariaDB twins of tests/integration/drivers/test_postgresql_open.py,
# with a temporary user of this run (dropped afterwards) that logs in to information_schema.
async def test_open_can_be_retried_on_the_same_driver_once_the_credentials_work(django_db_setup):
    # when
    outcome = await reopen_after_password_change()
    # then
    assert type(outcome.first_error) is OperationalError
    assert outcome.retry_error is None
    assert outcome.stats_after_retry.idle >= 1


async def test_a_retried_open_logs_in_as_the_temporary_user_which_is_dropped_afterwards(
    django_db_setup,
):
    # when
    outcome = await reopen_after_password_change()
    # then
    assert outcome.user_rows[0][0].startswith(TMP_LOGIN_PREFIX)
    assert outcome.user_dropped is True


async def test_a_borrow_that_cannot_log_in_fails_fast_as_a_django_operational_error(
    django_db_setup,
):
    # when
    outcome = await borrow_after_account_locked()
    # then
    assert type(outcome.error) is OperationalError
    assert isinstance(outcome.error.__cause__, asyncmy_error("OperationalError"))
    assert outcome.elapsed < outcome.acquire_timeout


async def test_close_after_a_failed_borrow_leaves_nothing_behind(django_db_setup):
    # when
    outcome = await borrow_after_account_locked()
    # then
    assert outcome.close_error is None
    assert outcome.close_elapsed < 4
    assert outcome.stats_after_close == PoolStats(in_use=0, idle=0, waiting=0)
    assert outcome.threads_opened == 1
    assert outcome.live_threads_after_close == 0


async def test_pool_stats_count_a_connection_that_is_still_opening_as_in_use(django_db_setup):
    # when
    stats = await pool_stats_while_a_connection_opens()
    # then: the slot being opened is in use (asyncmy counts it in the pool's size), and the
    # borrow that waits for it is waiting
    assert stats == PoolStats(in_use=1, idle=0, waiting=1)

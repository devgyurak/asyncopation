"""Passwords from a function against the live databases (ADR-0027)."""

from __future__ import annotations

import asyncio
import logging
import time

import pytest
from django.db import OperationalError
from psycopg_pool import PoolTimeout

from tests.support.backends import (
    MYSQL_FAMILY_ONLY,
    NOT_POSTGRESQL_ONLY,
    ORACLE_ONLY,
    POSTGRESQL_ONLY,
)
from tests.support.bare_select import SELECT_1
from tests.support.mysql_kill import WARNING, messages, short_kill_timeout
from tests.support.mysql_kill_live import drop_a_stream, settle
from tests.support.passwords import (
    SECRET_RESULT,
    ChainedPassword,
    FrozenPasswordError,
    NonLatin1Password,
    RecordingPassword,
    borrow_error,
    borrow_timeout_with_stored_error,
    borrow_twice_for_growth,
    borrow_until_success,
    cancel_borrow_password,
    cancel_open_call,
    cancel_partial_warmup,
    cancel_partial_warmup_cleanup,
    cancel_password_call,
    cancel_postgres_open_twice,
    cancel_postgres_startup_cleanup,
    close_after_stored_error,
    failed_partial_warmup,
    hang_borrow_and_recover,
    hang_first_connection,
    hang_pool_open_and_release,
    hang_pool_open_released_during_close,
    make_password_error,
    open_driver_error,
    open_error_while_handling,
    opened_password_driver,
    password_driver,
    password_environment,
    returns_a_list,
    setup_error,
    shorten_pool_wait,
    stored_password_error,
    temporary_login,
    traceback_names,
    warmup_password_failure,
)


async def test_the_function_opens_the_first_connection_and_a_pool_connection(django_db_setup):
    # given
    from django.db import connections

    recorder = RecordingPassword(connections.settings["default"]["PASSWORD"])
    # when
    async with (
        opened_password_driver(
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 0, "max_size": 2, "timeout": 5},
        ) as driver,
        driver.connection() as connection,
    ):
        rows = await connection.fetch_all(SELECT_1, None)
    # then
    assert rows == [(1,)]
    assert recorder.calls == ["default", "default"]


async def test_a_changed_password_is_used_when_the_pool_grows(django_db_setup):
    # given
    async with temporary_login("Aopw1Pass") as login:
        recorder = RecordingPassword(login.password)
        # when
        async with opened_password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 0, "max_size": 2, "timeout": 5},
        ) as driver:
            await borrow_twice_for_growth(driver, login, recorder, "Aopw2Pass")
            calls = list(recorder.calls)
            returned = list(recorder.returned)
    # then
    assert calls == ["default", "default", "default"]
    assert returned == ["Aopw1Pass", "Aopw1Pass", "Aopw2Pass"]


@pytest.mark.parametrize("kind", ["oserror", "timeout", "library"])
async def test_an_error_at_open_is_the_function_s_error_itself(django_db_setup, kind):
    # given
    expected = make_password_error(kind)
    recorder = RecordingPassword("unused")
    recorder.error = expected
    driver = password_driver(
        password=recorder,
        overrides={"PASSWORD": "wrong-static-password"},
        pool={"min_size": 0, "timeout": 2},
    )
    # when
    error, disconnect = await open_driver_error(driver)
    await driver.close()
    # then
    assert error is expected
    assert disconnect is False
    assert driver.is_disconnect(expected) is False


@POSTGRESQL_ONLY
@pytest.mark.parametrize("kind", ["oserror", "timeout", "library"])
async def test_a_password_error_when_the_postgres_pool_grows_is_the_cause_of_the_pool_timeout(
    django_db_setup, kind
):
    # given
    expected = make_password_error(kind)
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        async with (
            opened_password_driver(
                login=login,
                password=recorder,
                overrides={"PASSWORD": "wrong-static-password"},
                pool={"min_size": 0, "max_size": 2, "timeout": 0.3},
            ) as driver,
            driver.connection() as first,
        ):
            await first.fetch_all(SELECT_1, None)
            recorder.error = expected
            # when
            outcome = await borrow_error(driver)
            stored = stored_password_error(driver)
            original_disconnect = driver.is_disconnect(expected)
    # then
    assert isinstance(outcome.error, OperationalError)
    assert isinstance(outcome.error.__cause__, PoolTimeout)
    assert outcome.error.__cause__.__cause__ is expected
    assert outcome.disconnect is False
    assert original_disconnect is False
    assert stored is expected
    assert expected.__traceback__ is None


@POSTGRESQL_ONLY
async def test_a_provider_cancelled_error_when_the_postgres_pool_grows_is_the_pool_timeout_cause(
    django_db_setup,
):
    # given
    expected = asyncio.CancelledError("the token service cancelled the request")
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        async with (
            opened_password_driver(
                login=login,
                password=recorder,
                overrides={"PASSWORD": "wrong-static-password"},
                pool={"min_size": 0, "max_size": 2, "timeout": 0.3},
            ) as driver,
            driver.connection() as first,
        ):
            await first.fetch_all(SELECT_1, None)
            recorder.error = expected
            # when
            outcome = await borrow_error(driver)
            stored = stored_password_error(driver)
    # then
    assert isinstance(outcome.error, OperationalError)
    assert isinstance(outcome.error.__cause__, PoolTimeout)
    assert outcome.error.__cause__.__cause__ is expected
    assert outcome.disconnect is False
    assert stored is expected
    assert "the token service cancelled" not in str(outcome.error)


@NOT_POSTGRESQL_ONLY
async def test_a_provider_cancelled_error_when_the_pool_grows_is_an_operational_error(
    django_db_setup,
):
    # given
    expected = asyncio.CancelledError("the token service cancelled the request")
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        async with (
            opened_password_driver(
                login=login,
                password=recorder,
                overrides={"PASSWORD": "wrong-static-password"},
                pool={"min_size": 0, "max_size": 2, "timeout": 2},
            ) as driver,
            driver.connection() as first,
        ):
            await first.fetch_all(SELECT_1, None)
            recorder.error = expected
            # when
            outcome = await borrow_error(driver)
            original_disconnect = driver.is_disconnect(expected)
    # then
    assert isinstance(outcome.error, OperationalError)
    assert outcome.error.__cause__ is expected
    assert outcome.disconnect is False
    assert original_disconnect is False
    assert "the token service cancelled" not in str(outcome.error)


@NOT_POSTGRESQL_ONLY
@pytest.mark.parametrize("kind", ["oserror", "timeout", "library"])
async def test_a_password_error_when_the_pool_grows_is_the_function_s_error_itself(
    django_db_setup, kind
):
    # given
    expected = make_password_error(kind)
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        async with (
            opened_password_driver(
                login=login,
                password=recorder,
                overrides={"PASSWORD": "wrong-static-password"},
                pool={"min_size": 0, "max_size": 2, "timeout": 2},
            ) as driver,
            driver.connection() as first,
        ):
            await first.fetch_all(SELECT_1, None)
            recorder.error = expected
            # when
            outcome = await borrow_error(driver)
            original_disconnect = driver.is_disconnect(expected)
    # then
    assert outcome.error is expected
    assert outcome.disconnect is False
    assert original_disconnect is False


@POSTGRESQL_ONLY
async def test_a_later_success_clears_the_postgres_password_error(django_db_setup):
    # given
    expected = OSError("the token service did not answer")
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        async with (
            opened_password_driver(
                login=login,
                password=recorder,
                overrides={"PASSWORD": "wrong-static-password"},
                pool={"min_size": 0, "max_size": 2, "timeout": 0.3},
            ) as driver,
            driver.connection() as first,
        ):
            await first.fetch_all(SELECT_1, None)
            recorder.error = expected
            await borrow_error(driver)
            failed = stored_password_error(driver)
            recorder.error = None
            # when
            retry = await borrow_until_success(driver, within=5.0)
            cleared = stored_password_error(driver)
    # then
    assert failed is expected
    assert retry.rows == [(1,)]
    assert cleared is None


@POSTGRESQL_ONLY
async def test_close_clears_the_postgres_password_error(django_db_setup):
    # given
    expected = OSError("the token service did not answer")
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        async with (
            opened_password_driver(
                login=login,
                password=recorder,
                overrides={"PASSWORD": "wrong-static-password"},
                pool={"min_size": 0, "max_size": 2, "timeout": 0.3},
            ) as driver,
            driver.connection() as first,
        ):
            await first.fetch_all(SELECT_1, None)
            recorder.error = expected
            await borrow_error(driver)
            before_close = stored_password_error(driver)
        # when
        after_close = stored_password_error(driver)
    # then
    assert before_close is expected
    assert after_close is None


@POSTGRESQL_ONLY
async def test_a_hanging_function_times_out_a_postgres_connection_with_a_named_cause(
    django_db_setup,
):
    # when
    outcome = await hang_borrow_and_recover()
    # then
    assert isinstance(outcome.error, OperationalError)
    assert isinstance(outcome.cause, PoolTimeout)
    assert isinstance(outcome.cause.__cause__, TimeoutError)
    assert "RecordingPassword" in str(outcome.cause.__cause__)
    assert outcome.elapsed < 2.0
    assert outcome.function_cancelled is True
    assert outcome.retry_rows == [(1,)]
    assert outcome.retry_error is None
    assert outcome.stored is None


@NOT_POSTGRESQL_ONLY
async def test_a_hanging_function_times_out_a_borrow_with_a_named_cause(django_db_setup):
    # when
    outcome = await hang_borrow_and_recover()
    # then
    assert isinstance(outcome.error, OperationalError)
    assert isinstance(outcome.cause, TimeoutError)
    assert "RecordingPassword" in str(outcome.cause)
    assert "0.3" in str(outcome.cause)
    assert outcome.elapsed < 2.0
    assert outcome.function_cancelled is True
    assert outcome.retry_rows == [(1,)]
    assert outcome.retry_error is None
    assert outcome.stored is None


async def test_the_password_is_not_in_debug_logs_or_reprs(django_db_setup, caplog):
    # given
    async with temporary_login("S3cr3tPw") as login:
        recorder = RecordingPassword(login.password)
        caplog.set_level(logging.DEBUG)
        # when
        async with opened_password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "WrongStaticSecret"},
            pool={"min_size": 0, "timeout": 2},
        ) as driver:
            async with driver.connection() as connection:
                await connection.fetch_all(SELECT_1, None)
            text = f"{driver._config!r}\n{caplog.text}"
    # then
    assert "S3cr3tPw" not in text
    assert "WrongStaticSecret" not in text


async def test_a_cancel_while_the_password_function_runs_at_open_leaves_nothing_behind(
    django_db_setup,
):
    # given
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        driver = password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 0, "max_size": 2, "timeout": 1.0},
        )
        # when
        outcome = await cancel_open_call(driver, recorder)
    # then
    assert outcome.cancelled is True
    assert outcome.function_cancelled is True
    assert outcome.stats.in_use == 0
    assert outcome.stats.idle == 0
    assert outcome.stats.waiting == 0
    assert outcome.rows == [(1,)]
    assert outcome.error is None


@POSTGRESQL_ONLY
async def test_a_cancel_while_the_password_function_runs_in_a_postgres_borrow_recovers(
    django_db_setup,
):
    # given
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        async with opened_password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 0, "max_size": 1, "timeout": 0.3},
        ) as driver:
            # when
            outcome = await cancel_borrow_password(driver, recorder)
    # then
    assert outcome.cancelled is True
    assert outcome.function_cancelled is True
    assert outcome.retry_rows == [(1,)]
    assert outcome.retry_error is None


@NOT_POSTGRESQL_ONLY
async def test_a_cancel_while_the_password_function_runs_in_a_borrow_leaves_the_pool_empty(
    django_db_setup,
):
    # given
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        async with opened_password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 0, "max_size": 1, "timeout": 1.0},
        ) as driver:
            # when
            outcome = await cancel_password_call(driver, recorder)
    # then
    assert outcome.cancelled is True
    assert outcome.function_cancelled is True
    assert outcome.stats.in_use == 0
    assert outcome.stats.idle == 0
    assert outcome.stats.waiting == 0
    assert outcome.retry_rows == [(1,)]
    assert outcome.retry_error is None


@pytest.mark.parametrize("kind", ["oserror", "timeout", "library"])
async def test_setup_raises_the_function_s_error_itself(django_db_setup, kind):
    # given
    expected = make_password_error(kind)
    recorder = RecordingPassword("unused")
    recorder.error = expected
    # when
    async with password_environment(
        password=recorder,
        overrides={"PASSWORD": "wrong-static-password"},
        pool={"min_size": 0, "max_size": 2, "timeout": 2},
    ):
        error = await setup_error(["default"])
    # then
    assert error is expected
    assert recorder.calls == ["default"]


@POSTGRESQL_ONLY
async def test_a_pool_open_password_error_is_the_cause_of_the_pool_timeout(
    django_db_setup, monkeypatch
):
    # given
    shorten_pool_wait(monkeypatch, 0.2)
    expected = OSError("the token service did not answer")
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        recorder.error = expected
        recorder.fail_from_call = 2
        # when
        async with password_environment(
            password=recorder,
            overrides={"USER": login.user, "PASSWORD": "wrong-static-password"},
            pool={"min_size": 1, "max_size": 1, "timeout": 0.2},
        ):
            error = await setup_error(["default"])
    # then
    assert isinstance(error, OperationalError)
    assert isinstance(error.__cause__, PoolTimeout)
    assert error.__cause__.__cause__ is expected
    assert expected.__traceback__ is None


@POSTGRESQL_ONLY
async def test_a_provider_cancelled_error_in_a_postgres_pool_is_the_cause_of_the_pool_timeout(
    django_db_setup, monkeypatch
):
    # given
    shorten_pool_wait(monkeypatch, 0.2)
    expected = asyncio.CancelledError("the token service cancelled the request")
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        recorder.error = expected
        recorder.fail_from_call = 2
        # when
        async with password_environment(
            password=recorder,
            overrides={"USER": login.user, "PASSWORD": "wrong-static-password"},
            pool={"min_size": 1, "max_size": 1, "timeout": 0.2},
        ):
            error = await setup_error(["default"])
    # then
    assert isinstance(error, OperationalError)
    assert isinstance(error.__cause__, PoolTimeout)
    assert error.__cause__.__cause__ is expected
    assert "the token service cancelled" not in str(error)


@POSTGRESQL_ONLY
async def test_a_hanging_first_postgres_connection_raises_the_named_timeout_directly(
    django_db_setup,
):
    # when
    outcome = await hang_first_connection()
    # then
    assert isinstance(outcome.error, TimeoutError)
    assert outcome.cause is None
    assert "RecordingPassword" in str(outcome.error)
    assert "'default'" in str(outcome.error)
    assert "0.3" in str(outcome.error)
    assert outcome.disconnect is False
    assert outcome.stored is None


@MYSQL_FAMILY_ONLY
async def test_a_hanging_first_mysql_family_connection_raises_the_named_timeout_directly(
    django_db_setup,
):
    # when
    outcome = await hang_first_connection()
    # then
    assert isinstance(outcome.error, TimeoutError)
    assert outcome.cause is None
    assert "RecordingPassword" in str(outcome.error)
    assert "'default'" in str(outcome.error)
    assert "0.3" in str(outcome.error)
    assert outcome.disconnect is False
    assert outcome.stored is None


@ORACLE_ONLY
async def test_a_hanging_first_connection_is_the_cause_of_the_open_timeout(django_db_setup):
    # when
    outcome = await hang_first_connection()
    # then
    assert isinstance(outcome.error, OperationalError)
    assert isinstance(outcome.cause, TimeoutError)
    assert "RecordingPassword" in str(outcome.cause)
    assert "'default'" in str(outcome.cause)
    assert "0.3" in str(outcome.cause)
    assert outcome.disconnect is False
    assert outcome.stored is None


@POSTGRESQL_ONLY
async def test_a_hanging_pool_open_names_the_timeout_and_drops_a_late_error(
    django_db_setup, monkeypatch
):
    # when
    outcome = await hang_pool_open_and_release(monkeypatch)
    # then
    assert isinstance(outcome.error, OperationalError)
    assert isinstance(outcome.cause, PoolTimeout)
    assert isinstance(outcome.named_timeout, TimeoutError)
    assert "RecordingPassword" in str(outcome.named_timeout)
    assert "'default'" in str(outcome.named_timeout)
    assert "0.2" in str(outcome.named_timeout)
    assert outcome.stored_during is None
    assert outcome.stored_after is None
    assert outcome.elapsed < 2.0


@POSTGRESQL_ONLY
async def test_a_second_cancel_during_pool_close_still_forgets_the_stored_error(
    django_db_setup, monkeypatch
):
    # when
    outcome = await cancel_postgres_open_twice(monkeypatch)
    # then
    assert outcome.stored_before is not None
    assert outcome.stored_after is None
    assert outcome.cancelled is True


@POSTGRESQL_ONLY
async def test_a_second_cancel_during_startup_cleanup_closes_the_idle_sessions(
    django_db_setup, monkeypatch
):
    # when
    outcome = await cancel_postgres_startup_cleanup(monkeypatch)
    # then
    assert outcome.cancelled is True
    assert outcome.before_cancel == 1
    assert outcome.sessions == 0


@POSTGRESQL_ONLY
async def test_a_borrow_timeout_keeps_the_last_provider_error_over_a_running_retry(
    django_db_setup,
):
    # when
    outcome = await borrow_timeout_with_stored_error()
    # then
    assert isinstance(outcome.error, OperationalError)
    assert isinstance(outcome.cause, PoolTimeout)
    assert isinstance(outcome.chain, PermissionError)
    assert "credentials revoked" in str(outcome.chain)


@POSTGRESQL_ONLY
@pytest.mark.parametrize("fail", [False, True], ids=["succeeds", "fails"])
async def test_a_call_that_finishes_during_startup_cleanup_keeps_the_named_timeout_cause(
    django_db_setup, monkeypatch, fail
):
    # when
    outcome = await hang_pool_open_released_during_close(monkeypatch, fail=fail)
    # then
    assert isinstance(outcome.error, OperationalError)
    assert isinstance(outcome.cause, PoolTimeout)
    assert isinstance(outcome.named_timeout, TimeoutError)
    assert "RecordingPassword" in str(outcome.named_timeout)
    assert outcome.stored is None


async def test_a_non_str_result_raises_type_error_through_the_driver(django_db_setup):
    # given
    driver = password_driver(
        password=returns_a_list,
        overrides={"PASSWORD": "wrong-static-password"},
        pool={"min_size": 0, "timeout": 2},
    )
    # when
    error, disconnect = await open_driver_error(driver)
    await driver.close()
    # then
    assert type(error) is TypeError
    assert "returns_a_list" in str(error)
    assert "list" in str(error)
    assert SECRET_RESULT not in str(error)
    assert disconnect is False
    assert driver.is_disconnect(error) is False


async def test_an_error_with_a_cause_keeps_its_cause_context_and_traceback(django_db_setup):
    # given
    function = ChainedPassword()
    driver = password_driver(
        password=function,
        overrides={"PASSWORD": "wrong-static-password"},
        pool={"min_size": 0, "timeout": 2},
    )
    # when
    error, disconnect = await open_driver_error(driver)
    await driver.close()
    # then
    assert error is function.outer
    assert error.__cause__ is function.inner
    assert error.__context__ is function.inner
    assert "__call__" in traceback_names(error)
    assert disconnect is False


async def test_an_error_keeps_its_context_while_the_caller_handles_its_own(django_db_setup):
    # given
    function = ChainedPassword()
    driver = password_driver(
        password=function,
        overrides={"PASSWORD": "wrong-static-password"},
        pool={"min_size": 0, "timeout": 2},
    )
    # when
    error, disconnect = await open_error_while_handling(driver)
    await driver.close()
    # then
    assert error is function.outer
    assert error.__cause__ is function.inner
    assert error.__context__ is function.inner
    assert disconnect is False


async def test_a_provider_cancelled_error_at_open_is_an_operational_error(django_db_setup):
    # given
    expected = asyncio.CancelledError("the token service cancelled the request")
    recorder = RecordingPassword("unused")
    recorder.error = expected
    driver = password_driver(
        password=recorder,
        overrides={"PASSWORD": "wrong-static-password"},
        pool={"min_size": 0, "timeout": 2},
    )
    # when
    raised, disconnect = await open_driver_error(driver)
    await driver.close()
    # then
    assert isinstance(raised, OperationalError)
    assert raised.__cause__ is expected
    assert disconnect is False


async def test_a_frozen_exception_from_the_function_arrives_unchanged(django_db_setup):
    # given
    error = FrozenPasswordError("frozen")
    recorder = RecordingPassword("unused")
    recorder.error = error
    driver = password_driver(
        password=recorder,
        overrides={"PASSWORD": "wrong-static-password"},
        pool={"min_size": 0, "timeout": 2},
    )
    # when
    raised, disconnect = await open_driver_error(driver)
    await driver.close()
    # then
    assert raised is error
    assert disconnect is False


async def test_a_password_error_at_debug_does_not_log_the_password(django_db_setup, caplog):
    # given
    async with temporary_login("S3cr3tErrorPw") as login:
        recorder = RecordingPassword(login.password)
        recorder.error = ValueError("the token service did not answer")
        caplog.set_level(logging.DEBUG)
        driver = password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "WrongStaticErrorSecret"},
            pool={"min_size": 0, "timeout": 2},
        )
        # when
        error, _ = await open_driver_error(driver)
        await driver.close()
        text = f"{driver._config!r}\n{caplog.text}"
    # then
    assert isinstance(error, ValueError)
    assert "S3cr3tErrorPw" not in text
    assert "WrongStaticErrorSecret" not in text


@POSTGRESQL_ONLY
async def test_close_clears_the_error_even_when_the_pool_close_raises(django_db_setup):
    # given
    expected = OSError("the token service did not answer")
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        # when
        raised, after = await close_after_stored_error(
            login=login, recorder=recorder, expected=expected
        )
    # then
    assert isinstance(raised, RuntimeError)
    assert "close failed" in str(raised)
    assert after is None


@MYSQL_FAMILY_ONLY
async def test_kill_on_cancel_password_error_is_bounded_and_logged(django_db_setup, caplog):
    # given
    caplog.set_level(logging.WARNING, "asyncopation.drivers.mysql")
    async with temporary_login("Aopw1Pass") as login:
        recorder = RecordingPassword(login.password)
        async with opened_password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 1, "max_size": 4, "timeout": 5},
            kill_on_cancel=True,
        ) as driver:
            recorder.error = ValueError("the token service did not answer")
            started = time.monotonic()
            # when
            await drop_a_stream(driver)
            await settle(driver)
            elapsed = time.monotonic() - started
            text = "\n".join(messages(caplog, WARNING))
    # then
    assert elapsed < 5.0
    assert "was not killed" in text
    assert "the password function failed with ValueError" in text
    assert "the token service did not answer" not in text


@MYSQL_FAMILY_ONLY
async def test_a_non_latin1_password_is_rejected_without_the_value(django_db_setup):
    # given
    driver = password_driver(
        password=NonLatin1Password(),
        overrides={"PASSWORD": "wrong-static-password"},
        pool={"min_size": 0, "timeout": 2},
    )
    # when
    error, disconnect = await open_driver_error(driver)
    await driver.close()
    # then
    assert type(error) is ValueError
    assert "NonLatin1Password" in str(error)
    assert "latin1" in str(error)
    assert NonLatin1Password.value not in str(error)
    assert disconnect is False


@MYSQL_FAMILY_ONLY
async def test_a_non_latin1_password_is_not_in_a_kill_warning(django_db_setup, caplog):
    # given
    caplog.set_level(logging.WARNING, "asyncopation.drivers.mysql")
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        async with opened_password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 1, "max_size": 4, "timeout": 5},
            kill_on_cancel=True,
        ) as driver:
            recorder.password = NonLatin1Password.value
            # when
            await drop_a_stream(driver)
            await settle(driver)
            text = caplog.text
    # then
    assert "was not killed" in text
    assert "the password function failed with ValueError" in text
    assert "cannot be encoded as latin1" not in text
    assert NonLatin1Password.value not in text
    assert "UnicodeEncodeError" not in text


@MYSQL_FAMILY_ONLY
async def test_a_password_error_with_arg_1094_is_not_a_finished_session(django_db_setup, caplog):
    # given
    caplog.set_level(logging.DEBUG, "asyncopation.drivers.mysql")
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        async with opened_password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 1, "max_size": 4, "timeout": 5},
            kill_on_cancel=True,
        ) as driver:
            recorder.error = OSError(1094, "not really ended")
            # when
            await drop_a_stream(driver)
            await settle(driver)
            text = caplog.text
    # then
    assert "was not killed" in text
    assert "had ended" not in text


@MYSQL_FAMILY_ONLY
async def test_kill_on_cancel_hanging_password_is_bounded(django_db_setup, caplog):
    # given
    caplog.set_level(logging.WARNING, "asyncopation.drivers.mysql")
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        async with opened_password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 1, "max_size": 4, "timeout": 5},
            kill_on_cancel=True,
        ) as driver:
            recorder.hang = True
            started = time.monotonic()
            # when
            with short_kill_timeout():
                await drop_a_stream(driver)
                await settle(driver)
            elapsed = time.monotonic() - started
            text = "\n".join(messages(caplog, WARNING))
    # then
    assert elapsed < 1.0
    assert "no answer within" in text


@MYSQL_FAMILY_ONLY
async def test_kill_on_cancel_opens_its_connection_with_the_password_function(django_db_setup):
    # given
    async with temporary_login("Aopw1Pass") as login:
        recorder = RecordingPassword(login.password)
        async with opened_password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 1, "max_size": 4, "timeout": 5},
            kill_on_cancel=True,
        ) as driver:
            # when
            await drop_a_stream(driver)
            await settle(driver)
            calls = list(recorder.calls)
            killer_connected = driver._killer._own is not None
    # then
    assert calls == ["default", "default", "default"]
    assert killer_connected is True


@MYSQL_FAMILY_ONLY
async def test_a_failed_warm_up_closes_the_authenticated_sessions_already_opened(django_db_setup):
    # when
    outcome = await failed_partial_warmup()
    # then
    assert isinstance(outcome.error, ValueError)
    assert "the token service did not answer" in str(outcome.error)
    assert outcome.calls == ["default", "default", "default"]
    assert outcome.sessions == 0


@MYSQL_FAMILY_ONLY
async def test_a_cancelled_warm_up_closes_the_authenticated_sessions_already_opened(
    django_db_setup,
):
    # when
    outcome = await cancel_partial_warmup()
    # then
    assert outcome.cancelled is True
    assert outcome.function_cancelled is True
    assert outcome.sessions == 0


@MYSQL_FAMILY_ONLY
async def test_cancelling_the_cleanup_of_a_failed_warm_up_closes_every_session(django_db_setup):
    # when
    outcome = await cancel_partial_warmup_cleanup()
    # then
    assert outcome.cancelled is True
    assert outcome.still_draining is True
    assert outcome.sessions == 0


@MYSQL_FAMILY_ONLY
async def test_a_hanging_later_warm_up_connection_is_an_operational_error_with_named_cause(
    django_db_setup,
):
    # when
    outcome = await warmup_password_failure(hang=True)
    # then
    assert isinstance(outcome.error, OperationalError)
    assert type(outcome.cause) is TimeoutError
    assert "RecordingPassword" in str(outcome.cause)
    assert "'default'" in str(outcome.cause)
    assert "0.3" in str(outcome.cause)
    assert outcome.disconnect is False
    assert outcome.stored is None


@MYSQL_FAMILY_ONLY
async def test_a_provider_timeout_error_during_warm_up_keeps_its_identity(django_db_setup):
    # given
    expected = TimeoutError("the token service timed out")
    # when
    outcome = await warmup_password_failure(expected=expected)
    # then
    assert outcome.error is expected
    assert outcome.same_object is True
    assert outcome.disconnect is False

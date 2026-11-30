"""Drift: the messages and the logger name `async_atomic` / `on_commit` reproduce from Django
(ADR-0011 Validation) still appear in Django's `transaction.py` and `backends/base/base.py`."""

import pytest

from asyncopation.transaction.atomic import _HOOK_FAILED, _RUN_NOW_FAILED
from asyncopation.transaction.core import DURABLE_MESSAGE
from tests.support.transaction.unit_drift import (
    atomic_logger_name,
    django_base_logger_name,
    django_source,
    executor_broken_message,
    string_constants,
)
from tests.support.transaction.unit_gate import BROKEN_MESSAGE
from tests.support.transaction.unit_hooks import (
    AFTER_COMMIT_MESSAGE,
    CALLABLE_MESSAGE,
    DJANGO_LOGGER,
    RUN_NOW_MESSAGE,
)


def test_djangos_atomic_enter_raises_the_durable_message_of_the_port():
    # when
    found = string_constants(django_source("transaction.Atomic.__enter__"))
    # then
    assert DURABLE_MESSAGE in found


@pytest.mark.parametrize("message", [CALLABLE_MESSAGE, _RUN_NOW_FAILED])
def test_djangos_on_commit_has_the_messages_of_the_port(message):
    # when
    found = string_constants(django_source("base.BaseDatabaseWrapper.on_commit"))
    # then
    assert message in found


def test_djangos_run_and_clear_commit_hooks_has_the_after_commit_message():
    # when
    found = string_constants(django_source("base.BaseDatabaseWrapper.run_and_clear_commit_hooks"))
    # then
    assert _HOOK_FAILED in found


def test_the_hook_messages_of_the_tests_are_the_ports():
    # when
    messages = (RUN_NOW_MESSAGE, AFTER_COMMIT_MESSAGE)
    # then
    assert messages == (_RUN_NOW_FAILED, _HOOK_FAILED)


def test_djangos_broken_transaction_check_has_the_message_of_the_executor_gate():
    # when
    found = string_constants(
        django_source("base.BaseDatabaseWrapper.validate_no_broken_transaction")
    )
    # then
    assert executor_broken_message() in found


def test_the_gate_message_of_the_tests_is_the_executors():
    # when
    message = executor_broken_message()
    # then
    assert message == BROKEN_MESSAGE


def test_djangos_base_logger_has_the_name_the_tests_expect():
    # when
    name = django_base_logger_name()
    # then
    assert name == DJANGO_LOGGER


def test_on_commit_logs_on_djangos_base_logger():
    # when
    name = atomic_logger_name()
    # then
    assert name == django_base_logger_name()

"""Password-function errors are redacted in Django's request/security/dispatch/task logs (ADR-0027 Decision 9)."""

import logging

import pytest
from django.db import OperationalError
from django.dispatch import Signal
from django.http import HttpResponse
from django.utils.log import log_response

from asyncopation.connection.password_logs import (
    PasswordErrorLogFilter,
    install_password_log_filter,
)
from tests.support.password_calls import (
    CountingMapping,
    CountingUserDict,
    UnhashableFactory,
    depth_after_borrowed_factories,
    error_adding_filter,
    factory_that_adds,
    observer_that_fails_beside,
    plain_logging,
    report_of_a_wrong_setting,
)
from tests.support.passwords import (
    ArgsNoneError,
    BadMapping,
    CountingSequence,
    RaisingGetattrError,
    RecordingPassword,
    UnprintablePasswordError,
    counting_lazy_object,
    deeply_nested,
    marked_exception,
    marked_password_error,
    overlapping_password_error,
    password_error_receiver,
    replace_make_log_record,
)


async def test_a_request_log_with_a_password_error_hides_its_message(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token-secret-value\n\u20ac")
    wrapped = OperationalError("pool timeout")
    wrapped.__cause__ = error
    response = HttpResponse(status=500)
    # when
    log_response(
        "%s: %s",
        str(error),
        "/x",
        response=response,
        request=None,
        exception=wrapped,  # ty: ignore[unknown-argument]
    )
    # then
    assert "token-secret-value" not in caplog.text
    assert "\\u20ac" not in caplog.text
    assert "/x" in caplog.text
    assert "the password function failed with ValueError" in caplog.text
    assert caplog.records[0].exc_info is None


async def test_a_security_log_with_a_password_error_hides_its_message(caplog):
    # given
    install_password_log_filter()
    logger = logging.getLogger("django.security.SuspiciousOperation")
    caplog.set_level(logging.ERROR, logger.name)
    error = await marked_password_error("token-secret-value")
    # when
    log_response(
        str(error),
        response=HttpResponse(status=400),
        exception=error,  # ty: ignore[unknown-argument]
        logger=logger,
        level="error",
    )
    # then
    assert "token-secret-value" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text
    assert caplog.records[0].exc_info is None


async def test_a_normal_request_log_is_unchanged(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = RuntimeError("ordinary failure")
    # when
    log_response(
        "Internal Server Error: /x",
        response=HttpResponse(status=500),
        exception=error,  # ty: ignore[unknown-argument]
    )
    # then
    assert "ordinary failure" in caplog.text
    assert caplog.records[0].exc_info is not None


async def test_a_dispatch_log_with_a_password_error_hides_its_message(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.dispatch")
    error = await marked_password_error("token-secret-value")
    signal = Signal()
    signal.connect(password_error_receiver(error), weak=False)
    # when
    await signal.asend_robust(sender=None)
    # then
    assert "token-secret-value" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text
    assert caplog.records[0].exc_info is None


async def test_a_security_logger_created_after_install_hides_its_message(caplog):
    # given
    install_password_log_filter()
    logger = logging.getLogger("django.security.AfterInstallSuspiciousOperation")
    caplog.set_level(logging.ERROR, logger.name)
    error = await marked_password_error("token-secret-value-late")
    # when
    log_response(
        str(error),
        response=HttpResponse(status=400),
        exception=error,  # ty: ignore[unknown-argument]
        logger=logger,
        level="error",
    )
    # then
    assert "token-secret-value-late" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text
    assert caplog.records[0].exc_info is None


def test_make_log_record_still_works_after_install():
    # given
    install_password_log_filter()
    # when
    record = logging.makeLogRecord(dict={"name": "x", "msg": "hello"})
    # then
    assert record.name == "x"
    assert record.getMessage() == "hello"


async def test_install_restores_the_filter_after_another_record_factory_replaces_it(caplog):
    # given
    install_password_log_filter()
    logging.setLogRecordFactory(logging.LogRecord)
    install_password_log_filter()
    logger = logging.getLogger("django.security.AfterRecordFactoryReplaceOperation")
    caplog.set_level(logging.ERROR, logger.name)
    error = await marked_password_error("token-secret-value-factory")
    # when
    log_response(
        str(error),
        response=HttpResponse(status=400),
        exception=error,  # ty: ignore[unknown-argument]
        logger=logger,
        level="error",
    )
    # then
    assert "token-secret-value-factory" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_a_record_with_two_password_errors_hides_both_messages(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    first = await marked_password_error("token-secret-first")
    second = await marked_password_error("token-secret-second")
    # when
    logging.getLogger("django.request").error("one %s two %s", first, second)
    # then
    assert "token-secret-first" not in caplog.text
    assert "token-secret-second" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_a_percent_r_password_error_hides_its_repr(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token-secret-repr\n'\" \u20ac")
    # when
    logging.getLogger("django.request").error("failed: %r", error)
    # then
    assert "token-secret-repr" not in caplog.text
    assert "\\u20ac" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_a_short_password_error_message_does_not_corrupt_unrelated_log_text(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("e")
    # when
    logging.getLogger("django.request").error(
        "Internal Server Error: /x", exc_info=(type(error), error, error.__traceback__)
    )
    # then
    assert "Internal Server Error: /x" in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_a_reconstructed_log_record_is_filtered():
    # given
    install_password_log_filter()
    error = await marked_password_error("token-secret-reconstructed")
    # when
    record = logging.makeLogRecord(
        {
            "name": "django.security.ReconstructedOperation",
            "msg": str(error),
            "exc_info": (type(error), error, error.__traceback__),
        }
    )
    # then
    assert "token-secret-reconstructed" not in record.getMessage()
    assert record.exc_info is None
    assert "the password function failed with ValueError" in record.getMessage()


async def test_a_tasks_log_with_a_password_error_hides_its_message(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.tasks")
    error = await marked_password_error("token-secret-task")
    # when
    logging.getLogger("django.tasks").error(
        "task failed", exc_info=(type(error), error, error.__traceback__)
    )
    # then
    assert "token-secret-task" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text
    assert caplog.records[0].exc_info is None


async def test_a_percent_s_password_error_beside_a_word_character_hides_its_message(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token-secret-adjacent")
    # when
    logging.getLogger("django.request").error("failed_%sx", error)
    # then
    assert "token-secret-adjacent" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_an_unprintable_password_error_does_not_break_logging(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.tasks")
    error = await marked_exception(UnprintablePasswordError())
    # when
    logging.getLogger("django.tasks").error(
        "task failed", exc_info=(type(error), error, error.__traceback__)
    )
    # then
    assert "the password function failed with UnprintablePasswordError" in caplog.text


async def test_install_restores_make_log_record_after_replacement():
    # given
    install_password_log_filter()
    replace_make_log_record()
    install_password_log_filter()
    error = await marked_password_error("token-secret-reconstructed-replaced")
    # when
    record = logging.makeLogRecord(
        {
            "name": "django.security.ReplacedReconstruction",
            "msg": str(error),
            "exc_info": (type(error), error, error.__traceback__),
        }
    )
    # then
    assert "token-secret-reconstructed-replaced" not in record.getMessage()
    assert record.exc_info is None
    assert "the password function failed with ValueError" in record.getMessage()


async def test_a_password_error_passed_as_the_record_message_hides_its_message(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token-secret-message")
    # when
    logging.getLogger("django.request").error(error)
    # then
    assert "token-secret-message" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_a_short_password_message_adjacent_to_a_word_is_redacted(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("xy")
    # when
    logging.getLogger("django.request").error(
        "failed_xy_end", exc_info=(type(error), error, error.__traceback__)
    )
    # then
    assert "failed_xy_end" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_a_longer_password_message_embedded_in_a_word_is_redacted(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("bad")
    # when
    logging.getLogger("django.request").error(
        "failed_bad_end", exc_info=(type(error), error, error.__traceback__)
    )
    # then
    assert "failed_bad_end" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_an_unprintable_password_error_as_the_record_message_does_not_break_logging(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.tasks")
    error = await marked_exception(UnprintablePasswordError())
    # when
    logging.getLogger("django.tasks").error(error)
    # then
    assert "the password function failed with UnprintablePasswordError" in caplog.text


async def test_a_password_error_inside_a_list_argument_is_filtered(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token-secret-in-list")
    # when
    logging.getLogger("django.request").error("failed: %s", [error])
    # then
    assert "token-secret-in-list" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_a_password_error_in_a_mapping_argument_key_or_value_is_filtered(caplog):
    # given
    from collections import UserDict
    from types import MappingProxyType

    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token-secret-mapping")
    logger = logging.getLogger("django.request")
    # when
    logger.error("failed %(x)s", UserDict({"x": error}))
    logger.error("failed %(x)s", MappingProxyType({"x": error}))
    logger.error("failed %s", {error: "value"})
    # then
    assert "token-secret-mapping" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_a_cyclic_argument_with_a_password_error_does_not_raise_or_leak(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token-secret-cycle")
    values: list[object] = [error]
    values.append(values)
    # when
    logging.getLogger("django.request").error("failed %s", values)
    # then
    assert "token-secret-cycle" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_configure_reinstalls_replaced_logging_wrappers(fake):
    # given
    from asyncopation.connection import configure

    fake.override("default", ASYNCOPATION={"password": RecordingPassword("pw")})
    install_password_log_filter()
    replace_make_log_record()
    logging.setLogRecordFactory(logging.LogRecord)
    # when
    configure()
    error = await marked_password_error("token-secret-configure")
    record = logging.makeLogRecord(
        dict={
            "name": "django.security.ConfiguredOperation",
            "msg": str(error),
            "exc_info": (type(error), error, error.__traceback__),
        }
    )
    # then
    assert "token-secret-configure" not in record.getMessage()
    assert record.exc_info is None
    assert "the password function failed with ValueError" in record.getMessage()


async def test_replacing_a_password_message_does_not_rewrite_the_inserted_summary(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("failed")
    # when
    logging.getLogger("django.request").error("Internal error: %s", error)
    # then
    assert "Internal error: the password function failed with ValueError" in caplog.text
    assert "function the password function" not in caplog.text


async def test_overlapping_password_messages_are_redacted_as_one_span(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_exception(overlapping_password_error())
    # when
    logging.getLogger("django.request").error(
        "login: SECRET-first-part-second-part",
        exc_info=(type(error), error, error.__traceback__),
    )
    # then
    assert "SECRET" not in caplog.text
    assert "part-second-part" not in caplog.text
    assert "the password function failed with" in caplog.text


async def test_a_password_error_message_matching_a_summary_word_keeps_the_summary_intact(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("password")
    # when
    logging.getLogger("django.request").error("Internal error: %s", error)
    # then
    assert "Internal error: the password function failed with ValueError" in caplog.text
    assert "\u00a7" not in caplog.text


async def test_two_password_errors_of_different_classes_keep_both_summaries(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    first = await marked_exception(ValueError("token-secret-one"))
    second = await marked_exception(KeyError("token-secret-two"))
    # when
    logging.getLogger("django.request").error("first %s; second %s", first, second)
    # then
    assert "token-secret-one" not in caplog.text
    assert "token-secret-two" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text
    assert "the password function failed with KeyError" in caplog.text


async def test_a_password_error_message_that_is_a_marker_character_stays_redacted(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("\u00a7")
    # when
    logging.getLogger("django.request").error("Internal error: %s", error)
    # then
    assert "\u00a7" not in caplog.text
    assert "Internal error: the password function failed with ValueError" in caplog.text


async def test_a_password_error_containing_a_private_use_character_is_redacted(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token\ue000tail")
    # when
    logging.getLogger("django.request").error(
        "Internal error: token\ue000tail",
        exc_info=(type(error), error, error.__traceback__),
    )
    # then
    assert "token\ue000tail" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_a_password_error_wrapped_as_another_exception_argument_is_redacted(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token-secret-argument")
    outer = RuntimeError(error)
    # when
    logging.getLogger("django.request").error("failed: %s", outer)
    # then
    assert "token-secret-argument" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_a_password_error_in_a_container_inside_an_exception_argument_is_redacted(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token-secret-container")
    logger = logging.getLogger("django.request")
    # when
    logger.error("failed list: %s", RuntimeError([error]))
    logger.error("failed dict: %s", RuntimeError({"error": error}))
    # then
    assert "token-secret-container" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_a_password_error_wrapped_with_its_text_in_an_exception_argument_is_redacted(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token-secret-arg-text")
    outer = RuntimeError("ctx", error)
    # when
    logging.getLogger("django.request").error(
        "failed: %s", str(error), exc_info=(type(outer), outer, outer.__traceback__)
    )
    # then
    assert "token-secret-arg-text" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_a_password_error_nested_two_levels_in_an_exception_argument_is_redacted(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token-secret-nested")
    logger = logging.getLogger("django.request")
    # when
    logger.error(
        "failed: %s", str(error), exc_info=(RuntimeError, RuntimeError([("default", error)]), None)
    )
    logger.error(
        "failed dict: %s",
        str(error),
        exc_info=(RuntimeError, RuntimeError({"failures": [error]}), None),
    )
    # then
    assert "token-secret-nested" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_a_password_error_in_a_container_inside_exc_info_arg_text_is_redacted(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token-secret-excinfo-container")
    outer = RuntimeError([error])
    # when
    logging.getLogger("django.request").error(
        "failed: %s", str(error), exc_info=(type(outer), outer, outer.__traceback__)
    )
    # then
    assert "token-secret-excinfo-container" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_a_bare_exception_as_record_args_is_filtered():
    # given
    install_password_log_filter()
    error = await marked_password_error("token-secret-bare-args")
    record = logging.LogRecord("django.request", logging.ERROR, __file__, 1, "failed %s", (), None)
    record.__dict__["args"] = error
    # when
    PasswordErrorLogFilter().filter(record)
    # then
    assert "token-secret-bare-args" not in record.getMessage()
    assert "the password function failed with ValueError" in record.getMessage()


async def test_a_failing_mapping_in_an_exception_argument_does_not_break_logging(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    outer = RuntimeError(BadMapping())
    # when
    logging.getLogger("django.request").error(
        "ordinary failure", exc_info=(type(outer), outer, outer.__traceback__)
    )
    # then
    assert "ordinary failure" in caplog.text


async def test_a_password_error_with_failing_notes_does_not_break_logging(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = ValueError("failed")
    error.__dict__["__notes__"] = 5
    error = await marked_exception(error)
    # when
    logging.getLogger("django.request").error(
        "failed", exc_info=(type(error), error, error.__traceback__)
    )
    # then
    assert "the password function failed with ValueError" in caplog.text


async def test_a_password_error_cause_container_text_is_redacted(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = ValueError("password failed")
    error.__cause__ = RuntimeError(["token-secret-cause"])
    error = await marked_exception(error)
    # when
    logging.getLogger("django.request").error(
        "failed: %s", "token-secret-cause", exc_info=(type(error), error, error.__traceback__)
    )
    # then
    assert "token-secret-cause" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_an_ordinary_exception_with_a_lazy_argument_does_not_evaluate_it(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    calls: list[int] = []
    error = ValueError("no access for", counting_lazy_object(calls))
    # when
    logging.getLogger("django.request").error(
        "failed", exc_info=(type(error), error, error.__traceback__)
    )
    # then
    assert calls == []
    assert "failed" in caplog.text


async def test_a_lazy_log_argument_is_not_evaluated(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    calls: list[int] = []
    lazy = counting_lazy_object(calls)
    # when
    logging.getLogger("django.request").error("failed: %r %s", lazy, "x")
    # then
    assert calls == []
    assert "failed" in caplog.text


async def test_an_exception_with_none_args_does_not_break_logging(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = ArgsNoneError()
    # when
    logging.getLogger("django.request").error(
        "failed", exc_info=(type(error), error, error.__traceback__)
    )
    # then
    assert "failed" in caplog.text


async def test_an_ordinary_exception_with_raising_getattr_logs_without_error(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = RaisingGetattrError("ordinary")
    # when
    logging.getLogger("django.request").error(
        "failed", exc_info=(type(error), error, error.__traceback__)
    )
    # then
    assert "failed" in caplog.text


async def test_a_password_error_record_fails_closed_when_sanitizing_fails(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token-secret-deep")
    nested = deeply_nested(error, 3000)
    # when
    logging.getLogger("django.request").error("failed: %s", nested)
    # then
    assert "token-secret-deep" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_a_password_error_in_a_userlist_argument_is_redacted(caplog):
    # given
    from collections import UserList

    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token-secret-userlist")
    # when
    logging.getLogger("django.request").error("failed: %s", UserList([error]))
    # then
    assert "token-secret-userlist" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_an_ordinary_exception_with_a_sequence_argument_is_not_iterated(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    sequence = CountingSequence(["value"])
    error = ValueError("bad sequence", sequence)
    # when
    logging.getLogger("django.request").error(
        "failed", exc_info=(type(error), error, error.__traceback__)
    )
    # then
    assert sequence.iterations == 0
    assert "failed" in caplog.text


async def test_a_password_error_in_a_dict_values_view_is_redacted(caplog):
    # given
    install_password_log_filter()
    caplog.set_level(logging.ERROR, "django.request")
    error = await marked_password_error("token-secret-values-view")
    # when
    logging.getLogger("django.request").error("failed: %s", {"a": error}.values())
    # then
    assert "token-secret-values-view" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_the_logging_of_a_project_without_a_password_function_stays_as_it_is(fake):
    # given
    from asyncopation.connection import configure

    # when
    with plain_logging():
        make = logging.makeLogRecord
        configure()
        installed = (logging.getLogRecordFactory(), logging.makeLogRecord)
    # then
    assert installed == (logging.LogRecord, make)


async def test_configure_filters_the_logs_when_a_database_has_a_password_function(fake):
    # given
    from asyncopation.connection import configure

    fake.override("other", ASYNCOPATION={"password": RecordingPassword("pw")})
    # when
    with plain_logging():
        configure()
        factory = logging.getLogRecordFactory()
    # then
    assert factory is not logging.LogRecord


def test_a_record_is_not_searched_before_a_password_function_has_failed(monkeypatch, caplog):
    # given
    install_password_log_filter()
    monkeypatch.setattr("asyncopation.drivers.passwords._failures", False)
    details = CountingMapping(path="/x")
    # when
    logging.getLogger("django.request").error("failed: %(path)s", details)
    # then
    assert caplog.messages == ["failed: /x"]
    assert details.reads == 0


def test_a_factory_that_a_library_puts_back_is_not_wrapped_again():
    # when
    added = depth_after_borrowed_factories(times=5)
    # then
    assert added == 0


async def test_a_failing_observer_does_not_log_the_password_error_that_was_being_handled(caplog):
    # given
    install_password_log_filter()
    error = await marked_password_error("token-secret-observer")
    # when
    observer_that_fails_beside(error)
    # then
    assert "failed on query_finished" in caplog.text
    assert "the password function failed with ValueError" in caplog.text
    assert "token-secret-observer" not in caplog.text


async def test_the_alias_in_an_error_does_not_garble_the_path_of_a_request(caplog, configured):
    # given
    install_password_log_filter()
    error = await marked_exception(KeyError("default"))
    # when
    logging.getLogger("django.request").error(
        "Internal Server Error: %s", "/shops/default/orders/", exc_info=error
    )
    # then
    assert "Internal Server Error: /shops/default/orders/" in caplog.text
    assert "the password function failed with KeyError" in caplog.text


@pytest.mark.parametrize(("mapping", "reads"), [(CountingMapping, 0), (CountingUserDict, 1)])
async def test_after_a_failure_an_ordinary_record_is_searched_once(mapping, reads, caplog):
    # given: a subclass of a builtin type is read without its own methods
    install_password_log_filter()
    await marked_password_error("token")
    details = mapping(path="/x")
    # when
    logging.getLogger("django.request").error("failed: %(path)s", details)
    # then
    assert caplog.messages == ["failed: /x"]
    assert details.reads == reads


def test_a_record_factory_that_cannot_be_hashed_is_wrapped():
    # given
    factory = UnhashableFactory()
    # when
    with plain_logging():
        logging.setLogRecordFactory(factory)
        install_password_log_filter()
        logging.getLogger("project").error("hello")
        installed = logging.getLogRecordFactory()
    # then
    assert installed is not factory
    assert factory.made == 1


@pytest.mark.parametrize(
    ("name", "ours_around"),
    [("django.request", False), ("django.request", True), ("django.request.child", True)],
)
async def test_what_another_factory_adds_to_a_record_is_searched_too(name, ours_around, caplog):
    # given: the factory of a library calls ours and then changes the record
    install_password_log_filter()
    error = await marked_password_error("token-secret-added")
    # when
    with factory_that_adds(error, ours_around=ours_around):
        logging.getLogger(name).error("failed")
    # then
    assert "token-secret-added" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_what_an_earlier_filter_adds_to_a_record_is_searched_too(caplog, monkeypatch):
    # given: a filter of the project that runs before ours
    install_password_log_filter()
    logger = logging.getLogger("django.request")
    adding = error_adding_filter(await marked_password_error("token-secret-filter"))
    monkeypatch.setattr(logger, "filters", [adding, *logger.filters])
    # when
    logger.error("failed")
    # then
    assert "token-secret-filter" not in caplog.text
    assert "the password function failed with ValueError" in caplog.text


async def test_the_report_of_a_wrong_setting_does_not_show_the_password_beside_it(fake):
    # when
    report = await report_of_a_wrong_setting(fake)
    # then
    assert "unknown" in report
    assert "_prepare" in report
    assert "se-cret" not in report

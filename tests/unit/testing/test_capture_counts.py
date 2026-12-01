"""`capture_queries()` counts what Django 6.1's `CaptureQueriesContext` counts (ADR-0005 Decisions
2 and 7, issue #9): every statement, stream, SAVEPOINT statement and BEGIN / COMMIT / ROLLBACK."""

import asyncio

import pytest
from django.conf import settings

from tests.support.capture.scenarios import (
    FORMS,
    SELECT,
    UPDATE,
    Boom,
    Stop,
    cancelled_in_atomic,
    cancelled_statement,
    failing_call,
    lost_connection_in_atomic,
    on_both_aliases,
    one_statement,
    stopped_by_an_observer,
    suppressed_statement,
    transaction_script,
    two_transactions,
    unfinished,
    with_params,
)

PINNED = pytest.mark.parametrize("pinned", [False, True], ids=["borrowed", "pinned"])
EVERY_FORM = pytest.mark.parametrize("form", FORMS)


@EVERY_FORM
@PINNED
@pytest.mark.parametrize("op", ["fetch_all", "execute", "execute_many", "stream"])
async def test_one_statement_is_captured_once(execenv, op, pinned, form):
    # when
    run = await one_statement(op, form, pinned=pinned)
    # then
    assert run.error is None
    assert len(run.capture) == 1


@EVERY_FORM
async def test_a_committed_transaction_captures_every_statement_and_control_call(execenv, form):
    # when
    run = await transaction_script("commit", form)
    # then
    assert run.error is None
    assert run.sqls == ["BEGIN", SELECT, "SAVEPOINT sp", UPDATE, "RELEASE SAVEPOINT sp", "COMMIT"]


@EVERY_FORM
async def test_a_rolled_back_transaction_captures_every_statement_and_control_call(execenv, form):
    # when
    run = await transaction_script("rollback", form)
    # then
    assert run.error is None
    assert run.sqls == [
        "BEGIN",
        "SAVEPOINT sp",
        UPDATE,
        "ROLLBACK TO SAVEPOINT sp",
        "RELEASE SAVEPOINT sp",
        "ROLLBACK",
    ]


@EVERY_FORM
async def test_two_transactions_in_one_capture_finish_every_entry(execenv, form):
    # when: the second transaction's BEGIN, ... carry the same SQL objects as the first's
    run = await two_transactions(form)
    # then
    assert run.error is None
    assert len(run.capture) == 12
    assert unfinished(run.capture) == []


@pytest.mark.parametrize(
    ("script", "index", "sql"),
    [
        ("commit", 0, "BEGIN"),
        ("commit", -1, "COMMIT"),
        ("rollback", -1, "ROLLBACK"),
        ("rollback", 1, "SAVEPOINT sp"),
        ("rollback", 3, "ROLLBACK TO SAVEPOINT sp"),
        ("rollback", 4, "RELEASE SAVEPOINT sp"),
    ],
)
async def test_a_transaction_control_call_is_captured_finished_without_rowcount(
    execenv, script, index, sql
):
    # when
    run = await transaction_script(script)
    # then
    assert run.error is None
    assert run.capture[index].sql == sql
    assert run.capture[index].rowcount is None
    assert run.capture[index].time is not None
    assert run.capture[index].error is None


@pytest.mark.parametrize(
    ("using", "expected"),
    [("default", [SELECT]), ("other", [UPDATE])],
    ids=["default", "other"],
)
async def test_only_the_statements_of_the_captured_alias_are_captured(execenv, using, expected):
    # when
    run = await on_both_aliases(using)
    # then
    assert run.error is None
    assert run.sqls == expected


async def test_the_sql_is_captured_as_passed_with_its_placeholders(execenv):
    # when
    run = await with_params(params=False)
    # then
    assert run.error is None
    assert run.capture[0].sql == "SELECT %s"


async def test_parameters_are_not_captured_by_default(execenv):
    # when
    run = await with_params(params=False)
    # then
    assert run.error is None
    assert run.capture[0].params is None


async def test_parameters_are_captured_when_asked_for(execenv):
    # when
    run = await with_params(params=True)
    # then
    assert run.error is None
    assert run.capture[0].params == (7,)


async def test_a_finished_statement_is_captured_with_its_rowcount_and_time(execenv):
    # when
    run = await one_statement("fetch_all")
    # then
    assert run.error is None
    captured = run.capture[0]
    assert captured.rowcount == 1
    assert captured.time is not None
    assert captured.time >= 0
    assert captured.error is None


async def test_an_execute_many_is_captured_as_many(execenv):
    # when
    run = await one_statement("execute_many")
    # then
    assert run.error is None
    assert run.capture[0].many is True


@pytest.mark.parametrize(("op", "sql"), [("fetch_all", SELECT), ("begin", "BEGIN")])
async def test_a_failed_call_is_captured_with_its_error(execenv, op, sql):
    # when
    run = await failing_call(execenv, op)
    # then
    assert isinstance(run.error, Boom)
    assert run.capture[0].sql == sql
    assert run.capture[0].error is run.error
    assert run.capture[0].rowcount is None


async def test_a_statement_an_interceptor_suppressed_is_captured(execenv):
    # when
    run = await suppressed_statement()
    # then
    assert run.error is None
    assert run.sqls == [SELECT]
    assert run.capture[0].rowcount == 2
    assert execenv.default.statements == []


@pytest.mark.parametrize(("op", "sql"), [("fetch_all", SELECT), ("begin", "BEGIN")])
async def test_a_call_an_observer_stopped_before_the_driver_is_captured(execenv, op, sql):
    # when
    run = await stopped_by_an_observer(op)
    # then
    assert isinstance(run.error, Stop)
    assert run.capture[0].sql == sql
    assert run.capture[0].error is run.error
    assert execenv.default.statements == []


@PINNED
async def test_a_statement_cancelled_at_the_driver_is_captured_with_the_cancellation(
    execenv, pinned
):
    # when
    run = await cancelled_statement(execenv, pinned=pinned)
    # then
    assert isinstance(run.error, asyncio.CancelledError)
    assert len(run.capture) == 1
    assert isinstance(run.capture[0].error, asyncio.CancelledError)


async def test_parameters_are_captured_under_debug_without_asking(execenv, monkeypatch):
    # given
    monkeypatch.setattr(settings, "DEBUG", True)
    # when
    run = await with_params(params=False)
    # then
    assert run.error is None
    assert run.capture[0].params == (7,)


async def test_a_statement_cancelled_in_async_atomic_is_captured_without_a_rollback(execenv):
    # when: the cancellation breaks the transaction, so the block's exit sends nothing
    run = await cancelled_in_atomic(execenv)
    # then
    assert isinstance(run.error, asyncio.CancelledError)
    assert run.sqls == ["BEGIN", SELECT]
    assert isinstance(run.capture[1].error, asyncio.CancelledError)


async def test_a_call_after_a_lost_connection_in_async_atomic_is_refused_and_not_captured(execenv):
    # when: a statement loses the connection; a later call in the same block is refused
    lost = await lost_connection_in_atomic(execenv)
    # then: the server rolls back by itself, so neither a ROLLBACK nor the refused call is captured
    assert lost.later_error == "TransactionManagementError"
    assert lost.run.sqls == ["BEGIN", SELECT]
    assert type(lost.run.error).__name__ == "TransactionManagementError"

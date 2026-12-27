"""``RollbackTestCase`` (ADR-0025) over fake drivers: the order of its steps, which error a runner reports, and that
nothing the test left behind writes after the rollback. Under real runners: ``tests/integration/testing``."""

import asyncio

import pytest
from django.core.exceptions import ImproperlyConfigured

from asyncopation.connection import configure
from asyncopation.testing import rollback
from asyncopation.testing.rollback_driver import TRAITS, Traits
from tests.support.executors.fakes import DEFAULT_ROWS
from tests.support.lifecycle.fakes import FAKE_ENGINE, UNSUPPORTED_ENGINE
from tests.support.rollback.cases import (
    aliases_of,
    callback_after_a_test_on_the_same_loop,
    callback_inside_the_next_test,
    cancelled_while_a_pool_closes,
    child_of_another_task,
    class_that_cannot_be_configured,
    class_that_is_skipped_in_its_setup,
    expected_failure,
    in_the_context_of_the_class,
    outcome,
    query_after_a_test_on_the_same_loop,
    query_between_the_rollback_and_the_end,
    query_in_a_hook,
    stopped_by,
    task_of_a_synchronous_hook,
    with_a_task_of_the_driver,
    with_a_task_of_the_pool,
)
from tests.support.rollback.unit import notes_of

FRAME = ["begin", "asyncopation_t0", "asyncopation_t0", "rollback"]


@pytest.mark.parametrize(
    ("name", "steps", "failure", "error"),
    [
        ("test_passes", ["setup", "test", "teardown"], "", ""),
        ("test_fails", ["setup", "test", "teardown"], "AssertionError: test", ""),
        ("test_setup_fails", ["setup"], "", "ValueError: setup"),
        ("test_teardown_fails", ["setup", "test", "teardown"], "", "ValueError: teardown"),
        (
            "test_fails_and_teardown_fails",
            ["setup", "test", "teardown"],
            "AssertionError: test\nasyncTearDown() also raised ValueError('teardown')",
            "",
        ),
    ],
)
async def test_the_teardown_runs_when_the_setup_succeeded_and_the_first_error_counts(
    execenv, name, steps, failure, error
):
    # when
    ran = await outcome(execenv, "steps", name)
    # then
    assert ran.steps == steps
    assert "".join(ran.failures).strip().endswith(failure)
    assert "".join(ran.errors).strip().endswith(error)
    assert (len(ran.failures), len(ran.errors)) == (bool(failure), bool(error))
    # in every case it is rolled back
    assert ran.sent == FRAME


@pytest.mark.timeout(8)  # `close()` would wait 10 s for the stream
async def test_a_failed_test_with_a_half_read_stream_reports_its_own_error(execenv):
    # when
    ran = await outcome(execenv, "ends", "test_half_read_stream")
    # then
    assert ran.errors == []
    assert "AssertionError" in ran.failures[0]


async def test_a_task_that_was_left_in_a_statement_does_not_fail_the_test(execenv):
    # when: it is cancelled after a statement, which loses no transaction
    ran = await outcome(execenv, "ends", "test_task_in_a_statement")
    # then: at most the statement that it began before the cancel came
    assert ran.errors == ran.failures == []
    assert ran.sent[:3] == ["begin", "asyncopation_t0", "poll"]
    assert ran.sent[-2:] == ["asyncopation_t0", "rollback"]


async def test_a_task_that_was_left_in_a_failing_statement_leaves_it_undone(execenv, monkeypatch):
    # given: a server that takes no other statement until the failed one is undone
    monkeypatch.setitem(TRAITS, FAKE_ENGINE, Traits(failure_spoils=True))
    # when
    ran = await outcome(execenv, "ends", "test_task_in_a_statement_that_fails")
    # then: undone and released, before the statement of its cleanup
    assert ran.errors == ran.failures == []
    assert ran.sent == [
        *FRAME[:2],
        *["asyncopation_t1", "refused", "asyncopation_t1", "asyncopation_t1"],
        *["asyncopation_t2", "status", "asyncopation_t2"],
        *FRAME[2:],
    ]


async def test_a_statement_that_its_own_group_cancels_at_the_end_goes_on(execenv):
    # when: nobody but the task group cancels it, while the end of the test waits for it
    ran = await outcome(execenv, "ends", "test_statement_that_its_group_cancels")
    # then
    assert ran.errors == ran.failures == []
    assert ran.sent == [*FRAME[:2], "slow", *FRAME[2:]]


async def test_a_cancel_while_another_pool_closes_at_the_end_loses_nothing(execenv):
    # when
    ran = await outcome(execenv, "ends", "test_statement_cancelled_while_another_pool_closes")
    # then
    assert ran.errors == ran.failures == []
    assert ran.sent == [*FRAME[:2], "slow", *FRAME[2:]]


@pytest.mark.parametrize(
    ("name", "expected"),
    [("test_interrupted", KeyboardInterrupt), ("test_is_cancelled", asyncio.CancelledError)],
)
@pytest.mark.parametrize("is_expected", [False, True])
async def test_what_stops_the_run_in_a_teardown_wins_over_a_failed_test(
    execenv, name, expected, is_expected
):
    # when
    error = await stopped_by(execenv, name, is_expected=is_expected)
    # then
    assert isinstance(error, expected)
    assert notes_of(error) == ["the test had raised AssertionError('test')"]


def test_a_class_that_cannot_be_configured_leaves_no_transaction_of_django(execenv, monkeypatch):
    # when
    done, errors = class_that_cannot_be_configured(monkeypatch)
    # then: the last one is the cleanup of the class
    assert done == ["configure", "begin", "configure", "roll back", "configure"]
    assert errors == ["RuntimeError: a driver is open"]


@pytest.mark.parametrize(
    ("name", "note"),
    [("test_without_a_repr", "Odd (its repr failed)"), ("test_without_a_str", "found: Odd()")],
)
async def test_a_failing_repr_does_not_replace_the_error_of_the_test(execenv, name, note):
    # when
    ran = await outcome(execenv, "fails twice", name)
    # then
    assert ran.errors == []
    assert "AssertionError: test\n" in ran.failures[0]
    assert note in ran.failures[0]


def test_a_skip_in_the_setup_of_a_class_leaves_nothing_behind(execenv, monkeypatch):
    # when: neither Django nor pytest undoes a class for it
    done, is_checked, is_in_the_class = class_that_is_skipped_in_its_setup(monkeypatch)
    # then
    assert done == ["begin", "roll back"]
    assert not is_checked
    assert not is_in_the_class


async def test_a_task_that_setup_left_does_not_query_before_the_transaction(execenv):
    # when
    error, sent = await task_of_a_synchronous_hook(execenv)
    # then
    assert type(error) is RuntimeError
    assert sent == []


async def test_a_task_of_the_driver_is_ended_by_the_driver(execenv, monkeypatch):
    # given
    monkeypatch.setattr(rollback, "DEFAULT_TIMEOUT", 0.05)
    # when
    ended, errors = await with_a_task_of_the_driver(execenv)
    # then: the statement was cancelled, which is told
    assert ended == ["by the driver"]
    assert "a query was under way" in errors[0]


@pytest.mark.parametrize(
    ("hook", "message"),
    [
        ("setUpTestData", "Use asyncSetUp()"),
        ("setUp", "Use asyncSetUp()"),
        ("tearDown", "asyncTearDown() instead"),
    ],
)
def test_a_query_in_a_synchronous_hook_is_refused(execenv, monkeypatch, hook, message):
    # when: it would commit
    errors, sent = query_in_a_hook(execenv, hook, monkeypatch)
    # then
    assert len(errors) == 1
    assert message in errors[0]
    assert sent == []


async def test_a_fixture_may_open_the_pools_and_query_nothing(execenv):
    # when
    opened, error, sent = await in_the_context_of_the_class(execenv)
    # then
    assert opened == ["default", "other"]
    assert type(error) is RuntimeError
    assert "Use asyncSetUp()" in str(error)
    assert sent == []


async def test_the_tasks_of_the_pool_are_not_ended_with_those_of_the_test(execenv):
    # when: MySQL has one that kills cancelled statements, also when the connection is returned
    of_the_pool, of_the_test = await with_a_task_of_the_pool(execenv)
    # then
    assert of_the_pool == ["close()"]
    assert of_the_test == ["the test ended"]


@pytest.mark.parametrize(
    ("name", "expected", "unexpected", "error"),
    [
        ("test_fails", 1, 0, None),
        ("test_passes", 0, 1, None),
        ("test_passes_and_is_lost", 0, 0, "TransactionLost"),
        ("test_fails_and_is_lost", 0, 0, "ended before the test"),
        ("test_passes_and_teardown_fails", 0, 0, "ValueError: teardown"),
        ("test_setup_fails", 0, 0, "ValueError: setup"),
        ("test_setup_of_pytest_fails", 0, 0, "Failed: setup"),
        ("test_teardown_of_pytest_fails", 0, 0, "Failed: teardown"),
        ("test_fails_and_teardown_skips", 1, 0, None),
    ],
)
def test_an_expected_failure_is_that_of_the_test_method_only(
    execenv, name, expected, unexpected, error
):
    # when
    found = expected_failure(execenv, name)
    # then
    assert found[:2] == (expected, unexpected)
    assert len(found[2]) == (error is not None)
    assert (error or "") in "".join(found[2])


@pytest.mark.parametrize(
    ("alias", "open_before"), [("other", False), ("default", False), ("default", True)]
)
async def test_a_cancel_at_the_end_leaves_no_task_and_no_pool(execenv, alias, open_before):
    # when: "other" is closed before the tasks are ended, "default" with the transaction, or last of all
    error, ended, still_open, refuses = await cancelled_while_a_pool_closes(
        execenv, alias, open_before=open_before
    )
    # then
    assert isinstance(error, asyncio.CancelledError)
    assert ended
    assert still_open == []
    assert not refuses


async def test_a_cancel_at_the_end_does_not_hide_what_failed_there(execenv):
    # when
    error, *_ = await cancelled_while_a_pool_closes(execenv, "other", fails=True)
    # then
    assert isinstance(error, asyncio.CancelledError)
    assert "ValueError('close')" in "".join(notes_of(error))


async def test_a_task_that_another_one_starts_during_the_test_goes_on(execenv):
    # when: the runner's loop goes on after the test
    is_running = await child_of_another_task(execenv)
    # then
    assert is_running


async def test_the_error_of_a_task_that_is_ended_is_logged(execenv):
    # when
    ran = await outcome(execenv, "ends", "test_task_that_fails_when_it_is_ended")
    # then: as asyncio.run() does it
    assert ran.errors == ran.failures == []
    assert len(ran.steps) == 1
    assert "unhandled exception in task 'the worker'" in ran.steps[0]


@pytest.mark.timeout(5)
async def test_a_pool_that_does_not_open_does_not_stop_the_runner(execenv, monkeypatch):
    # given
    monkeypatch.setattr(rollback, "DEFAULT_TIMEOUT", 0.05)
    # when
    ran = await outcome(execenv, "ends", "test_other_pool_that_does_not_open")
    # then
    assert ran.errors == ran.failures == []
    assert ran.open == ran.leaked == []


async def test_a_second_cancel_does_not_interrupt_the_end_of_a_block(execenv):
    # when
    ran = await outcome(execenv, "ends", "test_task_cancelled_twice_in_a_block")
    # then
    assert ran.errors == ran.failures == []
    assert ran.steps == ["rolled back"]
    assert ran.sent[-3:] == ["asyncopation_t1", "asyncopation_t0", "rollback"]


@pytest.mark.timeout(4)  # nothing waits for the limit of 5 s
async def test_a_task_that_was_left_in_a_block_does_not_fail_the_test(execenv):
    # when
    ran = await outcome(execenv, "ends", "test_task_in_a_block")
    # then: its block is undone before the test is
    assert ran.errors == ran.failures == []
    assert ran.sent[-3:] == ["asyncopation_t1", "asyncopation_t0", "rollback"]


async def test_tasks_that_start_while_others_end_are_ended_too(execenv):
    # when
    ran = await outcome(execenv, "ends", "test_task_that_starts_another")
    # then: what they write is rolled back
    assert ran.errors == ran.failures == []
    assert ran.sent == [
        "begin",
        "asyncopation_t0",
        "cleanup 3",
        "cleanup 2",
        "cleanup 1",
        "cleanup 0",
        "asyncopation_t0",
        "rollback",
    ]


@pytest.mark.parametrize(
    ("name", "task"),
    [
        ("test_task_that_never_stops_starting_others", "again"),
        ("test_task_that_ignores_the_cancel", "stubborn"),
    ],
)
async def test_a_task_that_does_not_end_is_named(execenv, monkeypatch, name, task):
    # given
    monkeypatch.setattr(rollback, "DEFAULT_TIMEOUT", 0.05)
    # when
    ran = await outcome(execenv, "ends", name)
    # then
    assert task in ran.errors[0]
    assert "did not end when cancelled" in ran.errors[0]
    assert ran.sent == FRAME


async def test_a_statement_that_hangs_at_the_end_is_stopped(execenv, monkeypatch):
    # given
    monkeypatch.setattr(rollback, "DEFAULT_TIMEOUT", 0.05)
    # when
    ran = await outcome(execenv, "hanging", "test_task_whose_last_statement_hangs")
    # then: the transaction is lost with it, which is told after the first error
    assert "task 'hanging'" in ran.errors[0]
    assert "did not end when cancelled" in ran.errors[0]
    assert "rolled_back() also found: the transaction" in ran.errors[0]
    assert ran.open == ran.leaked == []


@pytest.mark.parametrize(
    ("name", "error", "skipped"),
    [
        ("test_nothing_else", "", ["why"]),
        ("test_teardown_fails", "ValueError: teardown", []),
        ("test_transaction_is_lost", "TransactionLost", []),
        ("test_transaction_is_lost_for_pytest", "TransactionLost", []),
        ("test_transaction_is_lost_for_an_xfail", "TransactionLost", []),
        ("test_pool_of_another_alias_does_not_close", "ValueError: close", []),
        ("test_task_does_not_end", "did not end when cancelled", []),
    ],
)
async def test_a_skip_does_not_hide_what_went_wrong(execenv, monkeypatch, name, error, skipped):
    # given
    monkeypatch.setattr(rollback, "DEFAULT_TIMEOUT", 0.05)
    # when
    ran = await outcome(execenv, "skips", name)
    # then
    assert ran.skipped == skipped
    assert error in "".join(ran.errors)
    assert len(ran.errors) == bool(error)


@pytest.mark.parametrize(
    ("name", "note"),
    [
        ("test_skip", ""),  # it is no error
        ("test_pytest_fail", "\nasyncTearDown() also raised teardown"),
        ("test_cancelled_task", "\nasyncTearDown() also raised CancelledError()"),
        (
            "test_cancelled_task_after_a_cancel_that_was_caught",
            "\nasyncTearDown() also raised CancelledError()",
        ),
    ],
)
async def test_what_the_teardown_raises_does_not_replace_the_failure(execenv, name, note):
    # when
    ran = await outcome(execenv, "fails twice", name)
    # then
    assert ran.errors == ran.skipped == []
    assert ran.failures[0].strip().endswith(f"AssertionError: test{note}")


async def test_a_task_that_does_not_end_is_logged_as_well(execenv, monkeypatch, caplog):
    # given: the runner may wait for it without a limit, and never print the error
    monkeypatch.setattr(rollback, "DEFAULT_TIMEOUT", 0.05)
    # when
    await outcome(execenv, "ends", "test_task_that_ignores_the_cancel")
    # then
    assert "'stubborn'" in caplog.text


async def test_a_callback_that_a_test_left_may_not_query_after_it(execenv):
    # when: the runner's own loop goes on
    error, rows, sent = await callback_after_a_test_on_the_same_loop(execenv)
    # then
    assert type(error) is RuntimeError
    assert "after the test has ended" in str(error)
    assert sent == []
    # what the test did not begin is free
    assert rows == DEFAULT_ROWS


async def test_a_callback_of_an_ended_test_does_not_get_the_transaction_of_the_next(execenv):
    # when
    error = await callback_inside_the_next_test(execenv)
    # then
    assert type(error) is RuntimeError
    assert "after the test has ended" in str(error)


async def test_a_query_between_the_rollback_and_the_end_is_refused(execenv, monkeypatch):
    # when: the pool of the loop is still open
    error, sent = await query_between_the_rollback_and_the_end(execenv, monkeypatch)
    # then
    assert type(error) is RuntimeError
    assert "after the test has ended" in str(error)
    assert sent == FRAME


async def test_a_query_after_the_rollback_is_refused_and_opens_no_pool(execenv):
    # when: a generator is finished by the end of the loop
    ran = await outcome(execenv, "ends", "test_generator_that_writes_when_the_loop_ends")
    # then
    assert ran.sent == FRAME
    assert ran.open == ran.leaked == []


async def test_a_loop_that_goes_on_after_the_test_may_query_again(execenv):
    # when
    rows = await query_after_a_test_on_the_same_loop(execenv)
    # then
    assert rows == DEFAULT_ROWS


async def test_the_pools_that_the_test_opened_are_closed(execenv):
    # when
    ran = await outcome(execenv, "ends", "test_pool_of_another_alias")
    # then
    assert ran.steps == ["other open: True", "ended by close()"]
    assert ran.open == ran.leaked == []


async def test_a_pool_that_does_not_close_does_not_hide_the_error_of_the_test(execenv):
    # when
    ran = await outcome(execenv, "ends", "test_fails_with_a_pool_that_does_not_close")
    # then
    assert ran.errors == []
    assert "AssertionError: test" in ran.failures[0]
    assert "ending the tasks of the test also raised ValueError('close')" in ran.failures[0]


@pytest.mark.parametrize("case", ["both", "all"])
async def test_each_of_its_databases_is_rolled_back(execenv, case):
    # when
    ran = await outcome(execenv, case, "test_databases")
    # then
    assert ran.errors == ran.failures == []
    assert ran.sent == ran.sent_to_other == [*FRAME[:2], "stmt", *FRAME[2:]]


async def test_the_limit_of_the_class_reaches_the_driver(execenv):
    # when
    ran = await outcome(execenv, "longer", "test_limit")
    # then
    assert ran.steps == ["7"]


@pytest.mark.parametrize(
    ("databases", "aliases"),
    [
        ({"default"}, ["default"]),
        ({"default", "unknown to us"}, ["default"]),
        ({"default", "theirs"}, ["default"]),
        ("__all__", ["default", "other"]),
    ],
)
async def test_its_databases_are_those_that_asyncopation_supports(execenv, databases, aliases):
    # given: one of another ENGINE
    execenv.fake.add_alias("theirs", "theirs_db", UNSUPPORTED_ENGINE)
    configure()
    # when
    found = aliases_of(databases)
    # then
    assert found == aliases


@pytest.mark.parametrize("databases", [set(), {"unknown to us"}])
async def test_a_case_without_a_supported_database_says_so(execenv, databases):
    # when / then
    with pytest.raises(ImproperlyConfigured, match="nothing to roll back"):
        aliases_of(databases)

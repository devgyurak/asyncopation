"""``RollbackTestCase`` (ADR-0025) over fake drivers: the order of its steps, which error a runner reports, and that
nothing the test left behind writes after the rollback. Under real runners: ``tests/integration/testing``."""

import pytest
from django.core.exceptions import ImproperlyConfigured

from asyncopation.connection import configure
from asyncopation.testing import rollback
from tests.support.executors.fakes import DEFAULT_ROWS
from tests.support.lifecycle.fakes import UNSUPPORTED_ENGINE
from tests.support.rollback.cases import (
    aliases_of,
    outcome,
    query_after_a_test_on_the_same_loop,
)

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
    # when: it is cancelled between two statements, which loses no transaction
    ran = await outcome(execenv, "ends", "test_task_in_a_statement")
    # then
    assert ran.errors == ran.failures == []
    assert ran.sent == ["begin", "asyncopation_t0", "poll", "asyncopation_t0", "rollback"]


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

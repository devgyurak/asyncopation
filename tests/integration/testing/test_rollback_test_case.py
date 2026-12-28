"""``RollbackTestCase`` and a fixture with ``rolled_back()`` as a project runs them (ADR-0025): each run is a process of
its own, and nothing of it may stay in the database."""

import pytest

from tests.support.backends import POSTGRESQL_ONLY
from tests.support.rollback.runs import (
    PASSED,
    debugged,
    names_left,
    run_with_django,
    run_with_pytest,
)

RUNNERS = {
    "django": run_with_django,
    "pytest-django": lambda tmp_path: run_with_pytest(tmp_path, "sample_cases"),
}


@pytest.mark.parametrize("runner", sorted(RUNNERS))
async def test_the_tests_of_a_project_run_and_leave_nothing(own_write_env, tmp_path, runner):
    # when
    report = RUNNERS[runner](tmp_path)
    # then
    assert report.outcomes.items() >= PASSED.items(), report.output
    # a failing one tells its own error
    assert "AssertionError" in report.of("Failing.test_fails")
    # what would not be rolled back, or not count our queries, raises
    assert "is not async" in report.of("Failing.test_is_synchronous")
    assert "assert_num_queries" in report.of("Failing.test_counts_django_s_queries")
    assert "on_commit() hooks" in report.of("Failing.test_captures_django_s_hooks")
    assert "TransactionEscapeError" in report.of("FactoryInSetUp.test_never_runs")
    assert "TransactionEscapeError" in report.of("FactoryInSetUpTestData.test_never_runs")
    assert await names_left() == []


@POSTGRESQL_ONLY  # what Django copies the database with is not installed everywhere for the others
async def test_the_parallel_runner_of_django_runs_them(own_write_env, tmp_path):
    # when
    report = run_with_django(
        tmp_path,
        "Passing",
        "WithASession",
        "LeavesATask",
        "InAnotherZone",
        "AfterThem",
        processes=2,
    )
    # then
    assert report.outcomes == PASSED, report.output


@pytest.mark.parametrize(
    ("options", "env"),
    [
        ((), {}),
        (("-p", "no:asyncio"), {"ROLLBACK_WITH_ANYIO": "1"}),
    ],
    ids=["pytest-asyncio", "anyio"],
)
async def test_a_fixture_with_rolled_back_leaves_nothing(own_write_env, tmp_path, options, env):
    # when
    report = run_with_pytest(tmp_path, "sample_fixtures", *options, **env)
    # then
    assert set(report.outcomes.values()) == {"passed"}, report.output
    assert len(report.outcomes) == 2
    assert await names_left() == []


def test_a_test_can_be_debugged_more_than_once(writable_db, lifecycle_configured):
    # when
    left = debugged("test_gather")
    # then: the method is the one of the class again
    assert "test_gather" not in left

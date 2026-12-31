"""A project backend in ENGINE beside Asyncopation's wrappers (ADR-0027 Decision 11)."""

from __future__ import annotations

import pytest

from tests.support.engine_override_live import (
    correct_connection_password,
    project_differential,
    project_guard,
    project_rolled_back,
)
from tests.support.rollback.runs import run_with_django_project


@pytest.fixture
def project_password(monkeypatch):
    monkeypatch.setenv("ASYNCOPATION_PROJECT_PASSWORD", correct_connection_password())


async def test_differential_reads_match_with_a_project_backend(readonly_db, project_password):
    # when
    result = await project_differential()
    # then
    assert result.async_outcome.snapshot == result.sync_outcome.snapshot
    assert result.async_outcome.queries == result.sync_outcome.queries
    assert result.async_outcome.error is result.sync_outcome.error is None


async def test_the_guard_still_checks_djangos_own_connection_of_a_project_backend(
    writable_db, project_password
):
    # when
    outcome = await project_guard()
    # then
    assert outcome.write_error == "TransactionEscapeError"
    assert outcome.read_warning == "TransactionEscapeWarning"
    assert outcome.allowed_error is None


async def test_rolled_back_works_with_a_project_backend(writable_db, project_password):
    # when
    outcome = await project_rolled_back()
    # then
    assert outcome.inside == 1
    assert outcome.after == 0


def test_rollback_test_case_works_with_a_project_backend(
    django_db_setup, tmp_path, project_password
):
    # when
    report = run_with_django_project(tmp_path, "Passing")
    # then
    assert report.problems() == {}
    assert report.outcomes["Passing.test_gather"] == "passed"
    assert report.outcomes["Passing.test_survives_the_lifespan_of_an_application"] == "passed"

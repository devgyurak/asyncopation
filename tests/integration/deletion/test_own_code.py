"""Deletions that run code of the project give Django's result on the live database (ADR-0023): functions and
handlers with a declared async version, handlers that need none, and QuerySet and model classes with their own
``delete()`` and ``update()``."""

import pytest

from tests.support.deletion.live_own_code import (
    CASES,
    ERRORS,
    compare,
    failed_after_the_sentinel,
    most_connections_at_once,
    stopped_in_a_declared_update,
)


@pytest.mark.parametrize("receivers", [False, True], ids=["no-receivers", "receivers"])
@pytest.mark.parametrize("name", list(CASES))
async def test_a_deletion_with_code_of_the_project_matches_django(delete_env, name, receivers):
    # when
    pair = await compare(name, receivers=receivers)
    # then
    assert (pair.ours.error, pair.ours.result) == (pair.django.error, pair.django.result)
    assert (pair.ours.rows, pair.ours.instances) == (pair.django.rows, pair.django.instances)
    assert pair.ours.calls == pair.django.calls


@pytest.mark.parametrize("name", list(CASES))
async def test_a_deletion_with_code_of_the_project_runs_django_s_statements(delete_env, name):
    # when
    pair = await compare(name, mode="in-block")
    # then
    assert pair.ours.shapes == pair.django.shapes


@pytest.mark.parametrize("name", ERRORS)
async def test_the_failing_cases_fail(delete_env, name):
    # when
    pair = await compare(name)
    # then: the comparison is not vacuous
    assert pair.django.error is not None


@pytest.mark.parametrize(
    ("block", "left"),
    [(False, ["a", "b", "deleted"]), (True, ["a", "b"])],
    ids=["alone", "in-a-block"],
)
async def test_what_an_async_version_wrote_stays_unless_a_block_is_open(delete_env, block, left):
    # when
    error, accounts = await failed_after_the_sentinel(block=block)
    # then
    assert (error, accounts) == ("DoesNotExist", left)


async def test_a_deletion_holds_no_connection_while_an_async_version_queries(delete_env):
    # when: otherwise a pool of one would wait for itself
    connections = await most_connections_at_once()
    # then
    assert connections == 1


@pytest.mark.parametrize(
    ("how", "error"), [("error", "UpdateFailed"), ("cancellation", "CancelledError")]
)
async def test_a_deletion_stopped_in_a_declared_update_is_rolled_back(delete_env, how, error):
    # when
    outcome = await stopped_in_a_declared_update(how)
    # then
    assert outcome == (error, True, True, True)

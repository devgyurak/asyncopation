"""Sessions in tests that roll back (ADR-0026 Decision 4)."""

import pytest
from django.test.client import AsyncClient as DjangoClient

from asyncopation.testing import AsyncClient, RollbackTestCase
from tests.support.sessions.requests import with_a_synchronous_one
from tests.support.sessions.rollback import (
    receiver_for_all_models,
    started_by,
    status_of,
    two_requests,
)


async def test_the_sessions_of_requests_are_in_the_transaction_of_the_test(session_env):
    # when
    seen = await two_requests()
    # then
    assert (seen.first, seen.second, seen.in_the_client) == ("written", "written", "written")
    assert (seen.rows, seen.left) == (1, 0)


async def test_a_receiver_for_all_models_does_not_send_the_session_to_the_thread(session_env):
    # when
    with receiver_for_all_models() as called:
        seen = await two_requests()
    # then
    assert (seen.first, seen.second) == ("written", "written")
    assert called == ["Session"]


@pytest.mark.parametrize("inside", [True, False], ids=["inside", "outside"])
async def test_a_synchronous_middleware_does_not_move_the_save_to_the_thread(session_env, inside):
    # when
    seen = await two_requests(with_a_synchronous_one(inside=inside))
    # then
    assert (seen.first, seen.second, seen.left) == ("written", "written", 0)


@pytest.mark.parametrize(
    ("view", "store", "expected"),
    [
        ("write_and_fail", "model not on the loop", 503),
        ("nothing", "asked in the thread", 200),
        ("write", "async override", 200),
        ("write", "model of the class", 200),
    ],
)
async def test_an_engine_of_the_project_answers_in_a_test(session_env, view, store, expected):
    # when
    status = await status_of(view, store=store)
    # then
    assert status == expected


def test_the_client_of_a_rollback_test_case_is_ours():
    # when
    client = RollbackTestCase.async_client_class
    # then
    assert client is AsyncClient


async def test_a_receiver_that_is_connected_for_django_s_client_is_called():
    # when
    called = await started_by(AsyncClient)
    # then
    assert called == await started_by(DjangoClient) == ["request_started"]

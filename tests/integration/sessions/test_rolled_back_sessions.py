"""Sessions in tests that roll back (ADR-0026 Decision 4)."""

import pytest
from django.test.client import AsyncClient as DjangoClient

from asyncopation.sessions.db import SessionStore
from asyncopation.testing import AsyncClient, RollbackTestCase, rolled_back
from tests.support.sessions.requests import IN_THE_THREAD, with_a_synchronous_one
from tests.support.sessions.rollback import (
    receiver_for_all_models,
    started_by,
    status_of,
    then,
    two_requests,
)
from tests.support.sessions.site import OwnAsave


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


@pytest.mark.parametrize("view", ["read_in_a_thread", *IN_THE_THREAD])
async def test_synchronous_code_does_not_lose_the_session_of_the_test(session_env, view):
    # when
    answer, kept = await then(view, **IN_THE_THREAD.get(view, {}))
    # then
    assert "Synchronous code was about to load a session" in answer
    assert kept == "written"


@pytest.mark.parametrize("view", ["flush_in_a_thread", "read_and_flush_in_a_thread"])
async def test_synchronous_code_does_not_leave_a_deleted_session_there(session_env, view):
    # when
    answer, kept = await then(view)
    # then
    assert "Synchronous code was about to delete a session" in answer
    assert kept == "written"


async def test_synchronous_code_can_start_a_session(session_env):
    # when
    seen = await two_requests(first="write_in_a_thread")
    # then
    assert (seen.first, seen.second) == ("written", "written by a synchronous view")


async def test_synchronous_code_uses_a_session_that_async_code_loaded(session_env):
    # when
    answer, kept = await then("read_and_add_message", **IN_THE_THREAD["add_message"])
    # then
    assert (answer, kept) == ("added", "written")


async def test_a_model_with_an_asave_of_its_own_is_saved_by_it(session_env):
    # given: save_base() of its parent is refused without it
    session = type("SessionStore", (SessionStore,), {"model": OwnAsave})()
    # when
    async with rolled_back():
        await session.acreate()
    # then
    assert session.session_key is not None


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

"""Sessions in tests that roll back (ADR-0026 Decision 4)."""

from django.test.client import AsyncClient as DjangoClient

from asyncopation.testing import AsyncClient, RollbackTestCase
from tests.support.sessions.rollback import started_by, two_requests


async def test_the_sessions_of_requests_are_in_the_transaction_of_the_test(session_env):
    # when
    seen = await two_requests()
    # then
    assert (seen.first, seen.second, seen.in_the_client) == ("written", "written", "written")
    assert (seen.rows, seen.left) == (1, 0)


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

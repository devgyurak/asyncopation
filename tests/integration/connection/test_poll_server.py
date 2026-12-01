"""`poll_server`: a wait whose predicate asks the server keeps one admin connection for the whole
wait and closes it however the wait ends (PostgreSQL, MySQL, MariaDB)."""

import asyncio

import pytest

from tests.support.live_backend import poll_server_ending

ENDINGS = pytest.mark.parametrize(
    ("ending", "raised"),
    [
        pytest.param("timeout", TimeoutError, id="timeout"),
        pytest.param("raises", RuntimeError, id="predicate-raises"),
        pytest.param("cancelled", asyncio.CancelledError, id="cancelled"),
    ],
)


@ENDINGS
async def test_poll_server_polls_on_one_admin_connection(readonly_db, ending, raised):
    # when
    outcome = await poll_server_ending(ending)
    # then: several polls, all on the same server session
    assert outcome.polls >= 3
    assert len(outcome.sessions) == 1


@ENDINGS
async def test_poll_server_closes_its_connection_and_raises_what_ended_the_wait(
    readonly_db, ending, raised
):
    # when
    outcome = await poll_server_ending(ending)
    # then
    assert outcome.error is raised
    assert outcome.session_ended is True

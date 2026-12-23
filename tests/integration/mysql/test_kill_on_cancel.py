"""``ASYNCOPATION["kill_on_cancel"]`` (ADR-0003 Decision 7): the server session of a cancelled statement or
a dropped stream ends at once. ``test_cancellation.py`` pins what happens without the option."""

import pytest

from tests.support.mysql_env import MYSQL_FAMILY
from tests.support.mysql_kill import DEBUG, LOGGER, WARNING, messages
from tests.support.mysql_kill_live import (
    cancel_a_burst,
    cancel_a_write_waiting_for_a_lock,
    cancel_after_the_killer_was_killed,
    close_while_a_write_waits,
    drop_a_stream,
    killing_driver,
    server_starts,
    session_after_a_statement,
    sessions_left_by_a_closed_driver,
    settle,
)

pytestmark = MYSQL_FAMILY


@pytest.fixture
async def killing(django_db_setup):
    async with killing_driver() as driver:
        yield driver


@pytest.mark.parametrize("transactional", [False, True], ids=["autocommit", "txn"])
async def test_a_cancelled_write_waiting_for_a_lock_ends_and_changes_nothing(
    killing, scratch, transactional
):
    # when
    wait = await cancel_a_write_waiting_for_a_lock(killing, scratch, transactional=transactional)
    # then: the session was gone before the lock was free, so its locks were too
    assert (wait.cancelled, wait.ended) == (True, True)
    assert wait.quantities == {"locked": 0, "own": 0}


async def test_a_statement_that_finishes_keeps_its_session(django_db_setup):
    # when
    async with killing_driver(max_size=1) as driver:
        first, second = await session_after_a_statement(driver)
    # then
    assert first == second


async def test_a_burst_of_cancels_adds_one_connection(killing, scratch):
    # when
    burst = await cancel_a_burst(killing, scratch)
    # then
    assert burst.ended == [True] * 4
    assert burst.killers == 1


async def test_a_killer_whose_own_session_was_killed_reconnects(killing, scratch):
    # when
    ended = await cancel_after_the_killer_was_killed(killing, scratch)
    # then
    assert ended == (True, True)


async def test_a_dropped_stream_s_session_is_killed(killing, caplog):
    # given
    caplog.set_level(DEBUG, LOGGER)
    # when
    error, session = await drop_a_stream(killing)
    await settle(killing)
    # then: killed, or already gone when the KILL arrived
    assert str(error) == "body failed"
    assert f"session {session} (KILL queued)" in messages(caplog, DEBUG)[0]
    assert messages(caplog, WARNING) == []


async def test_a_statement_that_outlasts_the_close_is_stopped(scratch):
    # when
    was_waiting, ended = await close_while_a_write_waits(scratch)
    # then
    assert (was_waiting, ended) == (True, True)


async def test_every_session_reads_the_same_start_of_the_server(killing):
    # when
    sessions, starts = await server_starts(killing)
    # then
    assert (sessions, len(starts)) == (2, 1)


async def test_closing_the_driver_leaves_no_session(scratch):
    # when
    ended, sessions = await sessions_left_by_a_closed_driver(scratch)
    # then
    assert (ended, sessions) == (True, 0)

"""``ASYNCOPATION["kill_on_cancel"]`` (ADR-0003 Decision 7) against scripted connections: which sessions
are killed, when none may be, what is retried, and how the worker ends."""

import pytest

from tests.support.mysql_fakes import asyncmy_error, lost_connection
from tests.support.mysql_kill import (
    CLOSED_WITH,
    DEBUG,
    LOGGER,
    NO_SUCH_THREAD,
    NOT_OWNER,
    STARTED,
    WARNING,
    FakeServer,
    FakeSession,
    behind_a_proxy,
    borrow_cancelled_while_read,
    borrow_when_the_first_connection_is_lost_while_read,
    close_while_borrowed,
    close_with_a_queued_kill,
    connections_opened_once_the_option_is_off,
    drop_connections,
    drop_more_than_the_queue_holds,
    first_killer,
    kills_asked_for_by_borrows_that_end_well,
    loop_ends_without_a_close,
    messages,
    reads_of_a_connection_borrowed_twice,
    server_error,
    short_kill_timeout,
    turned_off_with_a_kill_queued,
)


@pytest.fixture(autouse=True)
def every_level(caplog):
    caplog.set_level(DEBUG, LOGGER)


# -- which session ------------------------------------------------------------------------------------
async def test_the_session_of_a_dropped_connection_is_killed():
    # when
    killed = await drop_connections(FakeSession(7), killers=[FakeSession(99)])
    # then
    assert killed.queued == [True]
    assert killed.sent == ["KILL CONNECTION 7"]


async def test_one_connection_sends_every_kill():
    # when
    killed = await drop_connections(
        FakeSession(7), FakeSession(8), FakeSession(9), killers=[FakeSession(99)], at_once=True
    )
    # then
    assert killed.sent == ["KILL CONNECTION 7", "KILL CONNECTION 8", "KILL CONNECTION 9"]
    assert killed.connections == 1
    assert killed.kept == [True]


async def test_one_id_of_two_servers_is_two_sessions():
    # when: the pool reaches server b after a failover, while the KILL on server a waits
    killed = await drop_connections(
        FakeSession(7),
        FakeSession(7, FakeServer("b")),
        killers=[FakeSession(98), FakeSession(99, FakeServer("b"))],
        at_once=True,
    )
    # then
    assert killed.queued == [True, True]
    assert killed.sent == ["KILL CONNECTION 7", "KILL CONNECTION 7"]


async def test_the_queue_is_as_long_as_the_pool_is_large(caplog):
    # when
    queued, sent = await drop_more_than_the_queue_holds()
    # then: the one being sent, and two that wait
    assert queued == [True, True, True, False]
    assert sent == ["KILL CONNECTION 1", "KILL CONNECTION 2", "KILL CONNECTION 3"]
    assert "session 4 is left" in messages(caplog, WARNING)[0]


async def test_the_session_is_read_once_per_physical_connection():
    # when
    reads = await reads_of_a_connection_borrowed_twice()
    # then
    assert reads == 1


async def test_a_borrow_that_ends_with_its_connection_open_asks_for_no_kill():
    # when
    queued, sent, connected = await kills_asked_for_by_borrows_that_end_well()
    # then
    assert (queued, sent, connected) == (0, [], True)


# -- when the id may be another session's -------------------------------------------------------------
@pytest.mark.parametrize(
    "other",
    [FakeServer("b"), FakeServer(started=STARTED + 1), FakeServer(started=STARTED - 1)],
    ids=["another-server", "restarted-since", "before-a-restart"],
)
async def test_nothing_is_killed_on_another_server_or_after_a_restart(caplog, other):
    # when
    killed = await drop_connections(FakeSession(7), killers=[FakeSession(99, other)])
    # then
    assert killed.sent == []
    assert killed.kept == [False]
    assert "another server" in messages(caplog, WARNING)[0]


async def test_nothing_queued_is_sent_once_the_option_is_off(caplog):
    # when
    sent = await turned_off_with_a_kill_queued()
    # then
    assert sent == []
    assert "session 7 of 'default' was not killed" in messages(caplog, WARNING)[1]


async def test_the_worker_connects_no_more_once_the_option_is_off(caplog):
    # when
    opened, sent = await connections_opened_once_the_option_is_off()
    # then: the KILL of session 6 was sent and may have arrived, the one of session 7 was not
    assert (opened, sent) == (1, ["KILL CONNECTION 5", "KILL CONNECTION 6"])
    _, lost, off = messages(caplog, WARNING)
    assert "session 6" in lost
    assert "turned off" not in lost
    assert "session 7 of 'default' was not killed: the option was turned off" in off


async def test_a_killer_whose_own_handshake_id_differs_turns_the_option_off(caplog):
    # when
    killed = await drop_connections(
        FakeSession(7), FakeSession(8), killers=[FakeSession(99, handshake=90)]
    )
    # then
    assert (killed.queued, killed.sent, killed.kept) == ([True, False], [], [False])
    assert "behind a proxy" in messages(caplog, WARNING)[0]


async def test_a_handshake_id_that_is_not_the_connection_id_turns_the_option_off(caplog):
    # when
    queued, reads_of_the_next, sent = await behind_a_proxy()
    # then
    assert (queued, reads_of_the_next, sent) == ([False, False], 0, [])
    assert len(messages(caplog, WARNING)) == 1
    assert "behind a proxy" in messages(caplog, WARNING)[0]


async def test_a_connection_whose_session_cannot_be_read_is_served_without_a_kill(caplog):
    # when
    raw = FakeSession(7, reading_fails=server_error(1142, "SELECT command denied"))
    killed = await drop_connections(raw, killers=[FakeSession(99)])
    # then
    assert (killed.queued, killed.sent) == ([False], [])
    assert "cannot identify" in messages(caplog, WARNING)[0]


async def test_a_session_that_cannot_be_read_is_not_read_again(caplog):
    # when
    denied = server_error(1142, "SELECT command denied")
    reads = await reads_of_a_connection_borrowed_twice(denied)
    # then
    assert (reads, len(messages(caplog, WARNING))) == (1, 1)


async def test_a_server_that_answers_without_a_row_costs_one_read_and_no_connection(caplog):
    # when
    reads = await reads_of_a_connection_borrowed_twice(no_row=True)
    # then: the same connection serves the second borrow
    assert (reads, len(messages(caplog, WARNING))) == (1, 1)
    assert "the server answered None" in messages(caplog, WARNING)[0]


# -- retries ------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "failure",
    [
        lost_connection(),
        "hang",
        server_error(*CLOSED_WITH),
        RuntimeError("bad packet"),
        asyncmy_error("InternalError", "Packet sequence number wrong"),
    ],
    ids=["lost", "no-answer", "closed", "not-an-answer", "malformed"],
)
async def test_a_kill_on_an_idle_connection_that_died_is_sent_again_on_a_new_one(caplog, failure):
    # when: the first KILL opens the connection, the second finds it dead
    with short_kill_timeout():
        killed = await drop_connections(
            FakeSession(7),
            FakeSession(8),
            killers=[FakeSession(98, kills=[None, failure]), FakeSession(99)],
        )
    # then
    assert killed.sent == ["KILL CONNECTION 7", "KILL CONNECTION 8", "KILL CONNECTION 8"]
    assert killed.kept == [False, True]
    assert messages(caplog, WARNING) == []


async def test_a_connection_to_another_server_is_replaced_once():
    # when: after a failover the pool reaches server b, the killer's connection still a
    killed = await drop_connections(
        FakeSession(7),
        FakeSession(8, FakeServer("b")),
        killers=[FakeSession(98), FakeSession(99, FakeServer("b"))],
    )
    # then
    assert killed.sent == ["KILL CONNECTION 7", "KILL CONNECTION 8"]


@pytest.mark.parametrize("failure", [lost_connection(), "hang"], ids=["lost", "no-answer"])
async def test_a_kill_that_fails_on_a_new_connection_is_given_up(caplog, failure):
    # when
    with short_kill_timeout():
        killed = await drop_connections(
            FakeSession(7),
            FakeSession(8),
            killers=[FakeSession(98, kills=[failure]), FakeSession(99)],
        )
    # then: the next one gets a new connection
    assert killed.sent == ["KILL CONNECTION 7", "KILL CONNECTION 8"]
    assert len(messages(caplog, WARNING)) == 1


async def test_a_killer_s_connection_that_cannot_be_identified_is_closed():
    # given
    denied = FakeSession(98, reading_fails=server_error(1142, "SELECT command denied"))
    # when
    killed = await drop_connections(FakeSession(7), killers=[denied])
    # then
    assert (killed.sent, killed.kept) == ([], [False])


@pytest.mark.parametrize(
    "unreachable",
    [lost_connection(), FakeSession(98, reading_fails=lost_connection())],
    ids=["connect", "identity"],
)
async def test_a_killer_that_cannot_connect_is_logged_and_tries_again_for_the_next(
    caplog, unreachable
):
    # when
    killed = await drop_connections(
        FakeSession(7), FakeSession(8), killers=[unreachable, FakeSession(99)]
    )
    # then
    assert killed.sent == ["KILL CONNECTION 8"]
    assert len(messages(caplog, WARNING)) == 1


@pytest.mark.parametrize(("answer", "warnings"), [(NO_SUCH_THREAD, 0), (NOT_OWNER, 1)])
async def test_an_answer_of_the_server_is_final_and_keeps_the_connection(caplog, answer, warnings):
    # when
    killed = await drop_connections(
        FakeSession(6),
        FakeSession(7),
        FakeSession(8),
        killers=[FakeSession(99, kills=[None, server_error(*answer)])],
    )
    # then: a session that had ended is no problem
    assert killed.sent == ["KILL CONNECTION 6", "KILL CONNECTION 7", "KILL CONNECTION 8"]
    assert killed.connections == 1
    assert len(messages(caplog, WARNING)) == warnings


# -- the borrow ---------------------------------------------------------------------------------------
async def test_a_connection_lost_while_it_is_read_is_replaced_by_one_that_is_not_read():
    # when
    borrow = await borrow_when_the_first_connection_is_lost_while_read()
    # then
    assert borrow.served == 1
    assert borrow.released == [0, 1]
    assert borrow.reads == [1, 0]


async def test_a_borrow_cancelled_while_it_reads_hands_the_connection_back_closed():
    # when
    borrow = await borrow_cancelled_while_read()
    # then
    assert borrow.cancelled is True
    assert (borrow.released, borrow.connected) == ([0], [False])


async def test_a_dropped_connection_is_logged_for_debugging(caplog):
    # when
    await drop_connections(FakeSession(7), killers=[FakeSession(99)])
    # then
    assert "session 7 (KILL queued)" in messages(caplog, DEBUG)[0]


# -- the worker ---------------------------------------------------------------------------------------
@pytest.mark.parametrize(("what", "expected"), [("init_command", None), ("context", "none")])
async def test_the_worker_takes_nothing_from_the_user_s_session_or_the_opener(what, expected):
    # when
    seen = await first_killer(what)
    # then
    assert seen == expected


async def test_close_sends_the_queued_kills_first():
    # when
    closed = await close_with_a_queued_kill()
    # then
    assert closed.sent == ["KILL CONNECTION 7"]
    assert (closed.worker_done, closed.connected, closed.quit) == (True, [False], [True])
    assert closed.queued_afterwards is False


async def test_close_does_not_wait_for_a_kill_without_an_answer(caplog):
    # when
    closed = await close_with_a_queued_kill("hang")
    # then
    assert "closed before these sessions were killed: 7" in messages(caplog, WARNING)[0]
    assert closed.elapsed < 2
    assert (closed.worker_done, closed.connected) == (True, [False])


async def test_close_kills_the_session_of_a_connection_it_gave_up_on():
    # when
    sent, still_borrowed = await close_while_borrowed()
    # then
    assert (sent, still_borrowed) == (["KILL CONNECTION 7"], True)


def test_a_loop_that_ends_without_a_close_reports_nothing():
    # when
    connected, reported = loop_ends_without_a_close()
    # then
    assert (connected, reported) == ([False], [])

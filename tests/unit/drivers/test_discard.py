"""``AsyncDbConnection.discard()``: closes a connection, also under a statement of another task (ADR-0003)."""

import pytest
from django.db import Error

from tests.support.drivers.discard import (
    TWICE_AND_LATE,
    kills_after_a_discard,
    postgres_statement_under_way,
    recorded_after_a_discard_in_a_transaction,
)


async def test_a_postgres_statement_ends_although_its_socket_number_is_used_again():
    # when
    found = await postgres_statement_under_way()
    # then: psycopg waits on a number, which is that of the next connection by now
    assert found.same_number
    assert found.has_ended
    assert isinstance(found.error, Error)  # its class is not promised
    assert found.sent_after == []


@pytest.mark.parametrize("driver", list(TWICE_AND_LATE))
async def test_a_discarded_connection_is_not_lent_again_and_a_returned_one_is_left_alone(driver):
    # when
    is_closed, other_is_open = await TWICE_AND_LATE[driver]()
    # then
    assert is_closed
    assert other_is_open


async def test_the_session_of_a_discarded_connection_is_killed_once():
    # when
    sent = await kills_after_a_discard()
    # then
    assert sent == ["KILL CONNECTION 7"]


async def test_the_recorder_sends_no_rollback_for_a_discarded_connection():
    # when
    kinds = await recorded_after_a_discard_in_a_transaction()
    # then
    assert kinds == ["begin"]

"""The rollback gate of the pinned executor (ADR-0001 Decision 10b amendment, ADR-0011 Decision 8):
Django's `validate_no_broken_transaction` on the `transaction` slot, and the public `check_owner()`
and `close_streams()`."""

import pytest
from django.db.transaction import TransactionManagementError

from asyncopation import ConcurrentQueryError
from tests.support.executors.ops import OWNER_MESSAGE
from tests.support.transaction.unit_gate import (
    BROKEN_MESSAGE,
    GATED,
    UNGATED,
    busy_use_of_a_marked_pin,
    check_owner_of,
    child_use_of_a_marked_pin,
    close_streams_of_an_open_stream,
    closed_use_of_a_marked_pin,
    use_with_state,
)


@pytest.mark.parametrize("op", GATED)
async def test_a_marked_transaction_refuses_statements_streams_and_savepoints(execenv, op):
    # when
    gated = await use_with_state(execenv, op)
    # then
    assert type(gated.error) is TransactionManagementError
    assert str(gated.error) == BROKEN_MESSAGE


@pytest.mark.parametrize("op", GATED)
async def test_the_gate_error_is_raised_from_the_rollback_exception(execenv, op):
    # when
    gated = await use_with_state(execenv, op)
    # then
    assert gated.error is not None
    assert gated.error.__cause__ is gated.cause


@pytest.mark.parametrize("op", GATED)
async def test_a_refused_call_emits_no_event_and_reaches_no_driver(execenv, op):
    # when
    gated = await use_with_state(execenv, op)
    # then
    assert (gated.events, gated.sent) == ([], [])


@pytest.mark.parametrize("op", UNGATED)
async def test_begin_commit_and_rollback_are_not_gated(execenv, op):
    # when
    gated = await use_with_state(execenv, op)
    # then
    assert (gated.error, gated.sent) == (None, [op])


@pytest.mark.parametrize("op", GATED)
async def test_a_transaction_that_is_not_marked_is_not_gated(execenv, op):
    # when
    gated = await use_with_state(execenv, op, needs_rollback=False)
    # then
    assert gated.error is None


@pytest.mark.parametrize("op", ["fetch_all", "execute", "stream", "savepoint"])
async def test_a_child_task_on_a_marked_pin_gets_concurrent_query_error_first(execenv, op):
    # when
    error = await child_use_of_a_marked_pin(execenv, op)
    # then
    assert type(error) is ConcurrentQueryError
    assert str(error) == OWNER_MESSAGE


async def test_a_busy_marked_pin_gets_concurrent_query_error_first(execenv):
    # when
    error = await busy_use_of_a_marked_pin(execenv)
    # then
    assert type(error) is ConcurrentQueryError


async def test_a_closed_marked_pin_gets_concurrent_query_error_first(execenv):
    # when
    error = await closed_use_of_a_marked_pin(execenv)
    # then
    assert type(error) is ConcurrentQueryError


@pytest.mark.parametrize("where", ["child", "closed"])
async def test_check_owner_refuses_a_child_task_and_a_closed_pin(execenv, where):
    # when
    error = await check_owner_of(execenv, where)
    # then
    assert type(error) is ConcurrentQueryError


async def test_check_owner_accepts_the_owner_while_a_stream_is_open(execenv):
    # when
    error = await check_owner_of(execenv, "busy")
    # then
    assert error is None


async def test_close_streams_closes_an_open_stream_and_frees_the_executor(execenv):
    # when
    closed = await close_streams_of_an_open_stream(execenv)
    # then
    assert (closed.error, closed.closed, closed.next_rows) == (None, True, [(1,)])

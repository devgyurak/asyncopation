"""`async_atomic` blocks that end with a stream still open (ADR-0001 Decisions 7 and 10b, ADR-0003
Decision 5, ADR-0005 Decisions 1 and 7, ADR-0011 Decisions 3, 8, 11 and 12, amended 2026-12-01).

Tests without a marker hold on every backend. Where the backends differ the
test says so with its marker: `DRAINS_STREAMS_ONLY` (MySQL / MariaDB: an unbuffered stream is
drained, and a ROLLBACK with one open drops the connection) or `CLOSES_CURSORS_ONLY` (PostgreSQL
and Oracle: the cursor is closed without reading the rest; on Oracle that sends nothing)."""

import asyncio

import pytest
from django.db import InterfaceError, OperationalError

from asyncopation._django.transaction import TransactionManagementError
from asyncopation.transaction.core import MARKED_EXIT_MESSAGE
from tests.support.backends import CLOSES_CURSORS_ONLY, DRAINS_STREAMS_ONLY
from tests.support.transaction.live_sql import ScenarioError
from tests.support.transaction.live_stream_exits import (
    SHORT_STREAM_SQL,
    aclosing_cancelled,
    block_in_a_cancelling_task,
    drain_cancelled_by_a_timeout,
    exit_without_a_savepoint_to_drain,
    nested_block_cancelled_by_a_timeout,
    outermost_exit_with_an_open_stream,
    pin_exit_cancelled_while_another_task_closes,
    quiet_drain_cut_by_the_server,
    raw_pin_after_a_rollback_with_an_open_stream,
    stream_closed_by_another_task,
    transaction_continues_past_a_drain,
)

EXITS = pytest.mark.parametrize("how", ["error", "cancel"])
EXIT_ERRORS = pytest.mark.parametrize(
    ("how", "error_type"),
    [("error", ScenarioError), ("cancel", asyncio.CancelledError)],
    ids=["error", "cancel"],
)
CONTINUING_PATHS = pytest.mark.parametrize(
    "path", ["commit", "release", "break", "handled", "generator"]
)
LEVELS = pytest.mark.parametrize("level", ["outermost", "nested"])
CANCELLING = pytest.mark.parametrize("how", ["swallowed", "cleanup"])
NO_SAVEPOINT_EXITS = pytest.mark.parametrize(
    ("how", "error_type"),
    [("nosp-cancel", asyncio.CancelledError), ("marked", TransactionManagementError)],
    ids=["nosp-cancel", "marked"],
)
ROLLED_BACK_NESTED_THEN_OUTER = [
    "BEGIN",
    "SAVEPOINT sp1",
    "ROLLBACK TO SAVEPOINT sp1",
    "RELEASE SAVEPOINT sp1",
    "ROLLBACK",
]
BROKEN = "An error occurred in the current transaction"
GAVE_UP_DRAINING = "was not closed within the bound"
GAVE_UP_WAITING = "a stream close in another task did not finish within 0.2 s"
BROKEN_BY_THE_DRAIN = "closing a stream left open inside a transaction failed"


# --------------------------------------------------------------------------- outermost ROLLBACK
@EXIT_ERRORS
async def test_an_outermost_exit_with_an_open_stream_does_not_wait_for_a_drain(
    single_pool, how, error_type
):
    # when
    outcome = await outermost_exit_with_an_open_stream(single_pool, how=how)
    # then
    assert type(outcome.error) is error_type
    assert outcome.elapsed < 1.0


@EXITS
async def test_an_outermost_exit_with_an_open_stream_rolls_back_and_frees_its_locks(
    single_pool, how
):
    # when
    outcome = await outermost_exit_with_an_open_stream(single_pool, how=how)
    # then
    assert outcome.committed == []
    assert outcome.lock_wait < 3.0  # a lock still held lasts innodb_lock_wait_timeout (50 s)


@EXITS
async def test_an_outermost_exit_with_an_open_stream_counts_one_rollback_on_every_backend(
    single_pool, how
):
    # when
    outcome = await outermost_exit_with_an_open_stream(single_pool, how=how)
    # then
    assert outcome.controls == ["BEGIN", "ROLLBACK"]
    assert outcome.rollback_kinds == ["transaction"]
    assert outcome.rollback_errors == [None]


@EXITS
async def test_an_outermost_exit_with_an_open_stream_settles_the_pool(single_pool, how):
    # when
    outcome = await outermost_exit_with_an_open_stream(single_pool, how=how)
    # then
    assert outcome.pool_after == outcome.pool_before


@DRAINS_STREAMS_ONLY
@EXITS
async def test_the_mysql_family_drops_the_connection_of_an_unread_stream_at_rollback(
    single_pool, how
):
    # when
    outcome = await outermost_exit_with_an_open_stream(single_pool, how=how)
    # then
    assert outcome.same_connection is False
    assert (outcome.writes, outcome.aborts) == (0, 1)  # no ROLLBACK, no COM_QUIT: an abort


@CLOSES_CURSORS_ONLY
@EXITS
async def test_a_closing_backend_keeps_the_connection_of_an_unread_stream_at_rollback(
    single_pool, how
):
    # when
    outcome = await outermost_exit_with_an_open_stream(single_pool, how=how)
    # then
    assert outcome.same_connection is True


@DRAINS_STREAMS_ONLY
@EXITS
async def test_the_mysql_family_finishes_the_rollback_event_before_the_stream_s(single_pool, how):
    # when
    outcome = await outermost_exit_with_an_open_stream(single_pool, how=how)
    # then
    assert outcome.last_finished == ["ROLLBACK", "stream"]


@CLOSES_CURSORS_ONLY
@EXITS
async def test_a_closing_backend_finishes_the_stream_event_before_the_rollback(single_pool, how):
    # when
    outcome = await outermost_exit_with_an_open_stream(single_pool, how=how)
    # then
    assert outcome.last_finished == ["stream", "ROLLBACK"]


async def test_a_stream_read_to_its_end_keeps_the_connection_at_rollback(single_pool):
    # when
    outcome = await outermost_exit_with_an_open_stream(
        single_pool, how="error", sql=SHORT_STREAM_SQL, chunk=10
    )
    # then
    assert outcome.controls == ["BEGIN", "ROLLBACK"]
    assert outcome.same_connection is True


@DRAINS_STREAMS_ONLY
async def test_the_mysql_family_sends_the_rollback_of_a_stream_read_to_its_end(single_pool):
    # when
    outcome = await outermost_exit_with_an_open_stream(
        single_pool, how="error", sql=SHORT_STREAM_SQL, chunk=10
    )
    # then
    assert outcome.writes is not None
    assert outcome.writes > 0  # the block's ROLLBACK went out on the same connection
    assert outcome.aborts == 0


@DRAINS_STREAMS_ONLY
async def test_the_mysql_family_sends_the_rollback_of_a_buffered_stream(buffered_single_pool):
    # when
    outcome = await outermost_exit_with_an_open_stream(
        buffered_single_pool, how="error", sql=SHORT_STREAM_SQL
    )
    # then
    assert outcome.controls == ["BEGIN", "ROLLBACK"]
    assert outcome.same_connection is True
    assert outcome.writes is not None
    assert outcome.writes > 0  # the block's ROLLBACK went out on the same connection
    assert outcome.aborts == 0


async def test_a_second_cancellation_on_the_rollback_still_ends_quickly(single_pool):
    # when
    outcome = await outermost_exit_with_an_open_stream(single_pool, how="second-cancel")
    # then
    assert type(outcome.error) is asyncio.CancelledError
    assert outcome.elapsed < 1.0


async def test_a_second_cancellation_on_the_rollback_rolls_back_and_settles_the_pool(single_pool):
    # when
    outcome = await outermost_exit_with_an_open_stream(single_pool, how="second-cancel")
    # then
    assert outcome.committed == []
    assert outcome.pool_after == outcome.pool_before


# ------------------------------------------------------------------------- the transaction goes on
@CONTINUING_PATHS
async def test_a_long_drain_never_loses_a_transaction_that_goes_on(table, monkeypatch, path):
    # when
    outcome = await transaction_continues_past_a_drain(table, monkeypatch, path=path)
    # then
    assert outcome.error is None
    assert outcome.committed == ["a"]


@DRAINS_STREAMS_ONLY
@CONTINUING_PATHS
async def test_the_mysql_family_logs_one_warning_for_a_drain_past_the_bound(
    table, monkeypatch, path
):
    # when
    outcome = await transaction_continues_past_a_drain(table, monkeypatch, path=path)
    # then
    assert outcome.warnings == 1


@CLOSES_CURSORS_ONLY
@CONTINUING_PATHS
async def test_a_closing_backend_closes_the_cursor_without_draining(table, monkeypatch, path):
    # when
    outcome = await transaction_continues_past_a_drain(table, monkeypatch, path=path)
    # then
    assert outcome.elapsed < 0.5  # draining the rest takes about 1 s


@DRAINS_STREAMS_ONLY
async def test_a_timeout_during_the_commit_path_drain_stops_it_and_rolls_back(table, monkeypatch):
    # when
    outcome = await drain_cancelled_by_a_timeout(table, monkeypatch)
    # then
    assert type(outcome.error) is TimeoutError
    assert outcome.elapsed < 1.5  # the drain alone takes about 5 s
    assert outcome.controls == ["BEGIN"]  # no COMMIT: the cancelled drain broke the transaction
    assert outcome.committed == []


@DRAINS_STREAMS_ONLY
async def test_a_timeout_during_the_commit_path_drain_settles_the_pool(table, monkeypatch):
    # when
    outcome = await drain_cancelled_by_a_timeout(table, monkeypatch)
    # then
    assert outcome.pool_after == outcome.pool_before


@DRAINS_STREAMS_ONLY
async def test_a_commit_path_drain_cut_by_a_timeout_logs_one_warning(table, monkeypatch):
    # when
    outcome = await drain_cancelled_by_a_timeout(table, monkeypatch)
    # then
    assert outcome.warnings == 1  # the drain had passed the lowered bound (0.2 s) at 0.6 s


@CLOSES_CURSORS_ONLY
async def test_a_closing_backend_commits_before_the_timeout(table, monkeypatch):
    # when
    outcome = await drain_cancelled_by_a_timeout(table, monkeypatch)
    # then
    assert outcome.error is None
    assert outcome.controls == ["BEGIN", "COMMIT"]
    assert outcome.committed == ["a"]


# --------------------------------------------------------------------------- nested cancellation
async def test_a_cancelled_nested_exit_keeps_the_cancellation_and_ends_quickly(table, monkeypatch):
    # when
    outcome = await nested_block_cancelled_by_a_timeout(
        table, monkeypatch, rows="slow", around="outer"
    )
    # then
    assert type(outcome.nested_error) is asyncio.CancelledError
    assert type(outcome.outer_error) is asyncio.CancelledError
    assert type(outcome.final_error) is TimeoutError
    assert outcome.elapsed < 1.5
    assert outcome.committed == []


@DRAINS_STREAMS_ONLY
async def test_the_mysql_family_breaks_the_transaction_at_a_capped_nested_drain(table, monkeypatch):
    # when
    outcome = await nested_block_cancelled_by_a_timeout(
        table, monkeypatch, rows="slow", around="outer"
    )
    # then
    assert outcome.controls == ["BEGIN", "SAVEPOINT sp1"]  # nothing after the broken drain
    assert isinstance(outcome.rollback_exc, OperationalError)
    assert GAVE_UP_DRAINING in str(outcome.rollback_exc)


@CLOSES_CURSORS_ONLY
async def test_a_closing_backend_rolls_back_a_cancelled_nested_block_to_its_savepoint(
    table, monkeypatch
):
    # when
    outcome = await nested_block_cancelled_by_a_timeout(
        table, monkeypatch, rows="slow", around="outer"
    )
    # then
    assert outcome.controls == ROLLED_BACK_NESTED_THEN_OUTER
    assert outcome.rollback_exc is None


async def test_a_cancelled_nested_exit_with_a_short_remainder_rolls_back_to_its_savepoint(
    table, monkeypatch
):
    # when
    outcome = await nested_block_cancelled_by_a_timeout(
        table, monkeypatch, rows="short", around="outer"
    )
    # then
    assert outcome.controls == ROLLED_BACK_NESTED_THEN_OUTER
    assert type(outcome.final_error) is TimeoutError
    assert outcome.committed == []


@DRAINS_STREAMS_ONLY
async def test_the_mysql_family_refuses_the_outer_block_s_next_statement_after_a_capped_drain(
    table, monkeypatch
):
    # when
    outcome = await nested_block_cancelled_by_a_timeout(
        table, monkeypatch, rows="slow", around="nested", after="statement"
    )
    # then
    assert type(outcome.nested_error) is asyncio.CancelledError
    assert type(outcome.statement_error) is TransactionManagementError
    assert BROKEN in str(outcome.statement_error)
    assert type(outcome.final_error) is TransactionManagementError
    assert outcome.committed == []


@CLOSES_CURSORS_ONLY
async def test_a_closing_backend_lets_the_outer_block_go_on_after_a_nested_timeout(
    table, monkeypatch
):
    # when
    outcome = await nested_block_cancelled_by_a_timeout(
        table, monkeypatch, rows="slow", around="nested", after="statement"
    )
    # then
    assert type(outcome.nested_error) is asyncio.CancelledError
    assert (outcome.statement_error, outcome.final_error) == (None, None)
    assert outcome.committed == ["a", "c"]


@DRAINS_STREAMS_ONLY
async def test_the_mysql_family_outer_block_leaving_after_a_capped_drain_raises_a_marked_exit(
    table, monkeypatch
):
    # when
    outcome = await nested_block_cancelled_by_a_timeout(
        table, monkeypatch, rows="slow", around="nested", after="nothing"
    )
    # then
    assert type(outcome.final_error) is TransactionManagementError
    assert str(outcome.final_error) == MARKED_EXIT_MESSAGE
    assert getattr(outcome.final_error, "__cause__", None) is None
    assert GAVE_UP_DRAINING in " ".join(getattr(outcome.final_error, "__notes__", []))
    assert outcome.committed == []


@CLOSES_CURSORS_ONLY
async def test_a_closing_backend_s_outer_block_leaving_after_a_nested_timeout_commits(
    table, monkeypatch
):
    # when
    outcome = await nested_block_cancelled_by_a_timeout(
        table, monkeypatch, rows="slow", around="nested", after="nothing"
    )
    # then
    assert outcome.final_error is None
    assert outcome.committed == ["a"]


# --------------------------------------------------------------------------- a cancelling task
@DRAINS_STREAMS_ONLY
@CANCELLING
async def test_the_mysql_family_keeps_the_bound_on_a_cancelling_task_s_commit_path(
    table, monkeypatch, how
):
    # when
    outcome = await block_in_a_cancelling_task(table, monkeypatch, how=how, rows="slow")
    # then
    assert isinstance(outcome.error, OperationalError)
    assert GAVE_UP_DRAINING in str(outcome.error)
    assert outcome.elapsed < 2.0  # an unbounded drain takes about 5 s


@DRAINS_STREAMS_ONLY
@CANCELLING
async def test_the_mysql_family_sends_no_commit_past_the_bound_in_a_cancelling_task(
    table, monkeypatch, how
):
    # when
    outcome = await block_in_a_cancelling_task(table, monkeypatch, how=how)
    # then
    assert outcome.controls == ["BEGIN"]
    assert outcome.committed == []


@CLOSES_CURSORS_ONLY
@CANCELLING
async def test_a_closing_backend_commits_in_a_cancelling_task(table, monkeypatch, how):
    # when
    outcome = await block_in_a_cancelling_task(table, monkeypatch, how=how)
    # then
    assert outcome.error is None
    assert outcome.controls == ["BEGIN", "COMMIT"]
    assert outcome.committed == ["a"]


async def test_an_uncancelled_task_drains_without_a_bound_and_commits(table, monkeypatch):
    # when
    outcome = await block_in_a_cancelling_task(table, monkeypatch, how="uncancelled")
    # then
    assert outcome.error is None
    assert outcome.controls == ["BEGIN", "COMMIT"]
    assert outcome.committed == ["a"]


async def test_a_failed_stream_body_in_a_cancelling_task_keeps_its_exception(table, monkeypatch):
    # when
    outcome = await block_in_a_cancelling_task(table, monkeypatch, how="swallowed", body="failed")
    # then
    assert type(outcome.error) is ScenarioError
    assert outcome.committed == []


@DRAINS_STREAMS_ONLY
async def test_the_mysql_family_notes_the_capped_drain_on_the_failed_body(table, monkeypatch):
    # when
    outcome = await block_in_a_cancelling_task(table, monkeypatch, how="swallowed", body="failed")
    # then
    assert len(outcome.notes) == 1
    assert "closing the stream also raised" in outcome.notes[0]
    assert outcome.controls == ["BEGIN"]  # the transaction broke with the drain


@CLOSES_CURSORS_ONLY
async def test_a_closing_backend_rolls_back_after_a_failed_body_in_a_cancelling_task(
    table, monkeypatch
):
    # when
    outcome = await block_in_a_cancelling_task(table, monkeypatch, how="swallowed", body="failed")
    # then
    assert outcome.notes == []
    assert outcome.controls == ["BEGIN", "ROLLBACK"]


# --------------------------------------------------------------------------- another task's close
@LEVELS
async def test_a_cancelled_block_waits_for_another_task_s_close_only_up_to_the_bound(
    table, monkeypatch, level
):
    # when
    outcome = await stream_closed_by_another_task(table, monkeypatch, level=level, how="cancel")
    # then
    assert type(outcome.error) is asyncio.CancelledError
    assert outcome.elapsed < 1.5
    assert outcome.closer_error is None
    assert outcome.committed == []


@LEVELS
async def test_the_rollback_past_another_task_s_close_is_one_event_without_error(
    table, monkeypatch, level
):
    # when
    outcome = await stream_closed_by_another_task(table, monkeypatch, level=level, how="cancel")
    # then
    assert outcome.rollback_kinds == ["transaction"]
    assert outcome.rollback_errors == [None]
    assert outcome.pool_after == outcome.pool_before


async def test_an_outermost_rollback_does_not_wait_for_another_task_s_close(table, monkeypatch):
    # when
    outcome = await stream_closed_by_another_task(
        table, monkeypatch, level="outermost", how="cancel", wait=2.0
    )
    # then
    assert outcome.controls == ["BEGIN", "ROLLBACK"]
    assert outcome.elapsed < 1.0  # no wait at all (the bound is 2 s here)


async def test_a_failing_block_does_not_wait_for_another_task_s_close(table, monkeypatch):
    # when
    outcome = await stream_closed_by_another_task(
        table, monkeypatch, level="outermost", how="error"
    )
    # then
    assert type(outcome.error) is ScenarioError
    assert outcome.elapsed < 1.0  # the other task's drain takes about 5 s
    assert outcome.controls == ["BEGIN", "ROLLBACK"]
    assert outcome.committed == []


async def test_the_other_task_s_close_ends_quietly_when_a_failing_block_rolls_back(
    table, monkeypatch
):
    # when
    outcome = await stream_closed_by_another_task(
        table, monkeypatch, level="outermost", how="error"
    )
    # then
    assert outcome.closer_error is None
    assert outcome.closer_elapsed < 1.0


@DRAINS_STREAMS_ONLY
async def test_the_mysql_family_ends_a_cancelled_nested_exit_past_another_task_s_close(
    table, monkeypatch
):
    # when
    outcome = await stream_closed_by_another_task(table, monkeypatch, level="nested", how="cancel")
    # then
    assert outcome.controls == ["BEGIN", "SAVEPOINT sp1", "ROLLBACK"]


@CLOSES_CURSORS_ONLY
async def test_a_closing_backend_rolls_back_a_cancelled_nested_exit_to_its_savepoint(
    table, monkeypatch
):
    # when
    outcome = await stream_closed_by_another_task(table, monkeypatch, level="nested", how="cancel")
    # then
    assert outcome.controls == ROLLED_BACK_NESTED_THEN_OUTER


@DRAINS_STREAMS_ONLY
@LEVELS
async def test_the_mysql_family_ends_the_session_past_another_task_s_close(
    table, monkeypatch, level
):
    # when
    outcome = await stream_closed_by_another_task(
        table, monkeypatch, level=level, how="cancel", check_session=True
    )
    # then
    assert outcome.session_ended is True


@DRAINS_STREAMS_ONLY
@pytest.mark.parametrize("how", ["cancel", "second-cancel"])
async def test_the_mysql_family_writes_nothing_while_another_task_reads(table, monkeypatch, how):
    # when
    outcome = await stream_closed_by_another_task(table, monkeypatch, level="nested", how=how)
    # then
    assert outcome.writes == 0
    assert type(outcome.error) is asyncio.CancelledError


@DRAINS_STREAMS_ONLY
async def test_a_second_cancellation_ends_the_wait_for_another_task_s_close_at_once(
    table, monkeypatch
):
    # when
    outcome = await stream_closed_by_another_task(
        table, monkeypatch, level="nested", how="second-cancel", wait=1.0
    )
    # then
    assert outcome.elapsed < 0.5  # the bound is 1 s here
    assert outcome.controls == ["BEGIN", "SAVEPOINT sp1", "ROLLBACK"]


@DRAINS_STREAMS_ONLY
@LEVELS
async def test_the_mysql_family_ends_a_commit_path_wait_cancelled_by_a_first_cancellation(
    table, monkeypatch, level
):
    # when
    outcome = await stream_closed_by_another_task(
        table, monkeypatch, level=level, how="cancel-at-commit", wait=1.0
    )
    # then
    assert type(outcome.error) is asyncio.CancelledError
    assert outcome.elapsed < 0.5  # neither the drain (about 5 s) nor the bound (1 s here)
    assert outcome.controls[-1] == "ROLLBACK"
    assert outcome.committed == []


@DRAINS_STREAMS_ONLY
async def test_the_mysql_family_ends_a_savepoint_rollback_wait_cancelled_by_a_first_cancellation(
    table, monkeypatch
):
    # when
    outcome = await stream_closed_by_another_task(
        table, monkeypatch, level="nested", how="error-then-cancel", wait=1.0
    )
    # then
    assert type(outcome.error) is asyncio.CancelledError
    assert outcome.elapsed < 0.5  # neither the drain (about 5 s) nor the bound (1 s here)
    assert outcome.controls == ["BEGIN", "SAVEPOINT sp1", "ROLLBACK"]
    assert outcome.committed == []


@DRAINS_STREAMS_ONLY
async def test_a_drain_that_loses_the_connection_breaks_the_transaction_before_commit(
    table, monkeypatch
):
    # when
    outcome = await stream_closed_by_another_task(
        table, monkeypatch, level="outermost", how="killed"
    )
    # then
    assert type(outcome.error) is TransactionManagementError
    assert str(outcome.error) == MARKED_EXIT_MESSAGE  # the lost drain broke the transaction
    assert outcome.controls == ["BEGIN"]  # no COMMIT tried on the lost connection
    assert outcome.committed == []


@DRAINS_STREAMS_ONLY
async def test_a_drain_lost_in_another_task_is_not_raised_in_that_task(table, monkeypatch):
    # when
    outcome = await stream_closed_by_another_task(
        table, monkeypatch, level="outermost", how="killed"
    )
    # then
    assert outcome.closer_error is None  # nobody awaits a finalizer's task


@DRAINS_STREAMS_ONLY
async def test_a_drain_lost_in_another_task_is_named_on_the_block_s_error(table, monkeypatch):
    # when
    outcome = await stream_closed_by_another_task(
        table, monkeypatch, level="outermost", how="killed"
    )
    # then
    assert "the transaction was broken by" in " ".join(outcome.notes)
    assert BROKEN_BY_THE_DRAIN in " ".join(outcome.notes)


@CLOSES_CURSORS_ONLY
async def test_a_closing_backend_commits_after_another_task_closed_the_stream(table, monkeypatch):
    # when
    outcome = await stream_closed_by_another_task(
        table, monkeypatch, level="outermost", how="commit"
    )
    # then
    assert (outcome.error, outcome.closer_error) == (None, None)
    assert outcome.controls == ["BEGIN", "COMMIT"]
    assert outcome.committed == ["a"]


@DRAINS_STREAMS_ONLY
@pytest.mark.parametrize(
    ("level", "expected"),
    [("outermost", ["BEGIN", "ROLLBACK"]), ("nested", ["BEGIN", "SAVEPOINT sp1", "ROLLBACK"])],
    ids=["outermost", "nested"],
)
async def test_the_mysql_family_ends_a_cancelling_task_s_block_past_another_task_s_close(
    table, monkeypatch, level, expected
):
    # when
    outcome = await stream_closed_by_another_task(table, monkeypatch, level=level, how="swallowed")
    # then
    assert type(outcome.error) is TransactionManagementError
    assert GAVE_UP_WAITING in str(outcome.error)
    assert outcome.controls == expected
    assert outcome.committed == []


@CLOSES_CURSORS_ONLY
@pytest.mark.parametrize(
    ("level", "expected"),
    [
        ("outermost", ["BEGIN", "COMMIT"]),
        ("nested", ["BEGIN", "SAVEPOINT sp1", "RELEASE SAVEPOINT sp1", "COMMIT"]),
    ],
    ids=["outermost", "nested"],
)
async def test_a_closing_backend_commits_a_cancelling_task_s_block(
    table, monkeypatch, level, expected
):
    # when
    outcome = await stream_closed_by_another_task(table, monkeypatch, level=level, how="swallowed")
    # then
    assert outcome.error is None
    assert outcome.controls == expected
    assert outcome.committed == ["a"]


@LEVELS
async def test_aclosing_in_a_cancelled_block_keeps_the_cancellation(table, monkeypatch, level):
    # when
    outcome = await aclosing_cancelled(table, monkeypatch, level=level)
    # then
    assert type(outcome.error) is asyncio.CancelledError
    assert outcome.elapsed < 1.0
    assert outcome.committed == []


@DRAINS_STREAMS_ONLY
@pytest.mark.parametrize(
    ("level", "expected"),
    [("outermost", ["BEGIN"]), ("nested", ["BEGIN", "SAVEPOINT sp1"])],
    ids=["outermost", "nested"],
)
async def test_the_mysql_family_breaks_the_transaction_when_aclosing_caps_the_drain(
    table, monkeypatch, level, expected
):
    # when
    outcome = await aclosing_cancelled(table, monkeypatch, level=level)
    # then
    assert outcome.controls == expected


@CLOSES_CURSORS_ONLY
@pytest.mark.parametrize(
    ("level", "expected"),
    [("outermost", ["BEGIN", "ROLLBACK"]), ("nested", ROLLED_BACK_NESTED_THEN_OUTER)],
    ids=["outermost", "nested"],
)
async def test_a_closing_backend_rolls_back_a_block_cancelled_inside_aclosing(
    table, monkeypatch, level, expected
):
    # when
    outcome = await aclosing_cancelled(table, monkeypatch, level=level)
    # then
    assert outcome.controls == expected


# --------------------------------------------------------------------------- a raw pin()
async def test_a_raw_pin_after_a_rollback_with_an_open_stream_is_not_broken(table):
    # when
    outcome = await raw_pin_after_a_rollback_with_an_open_stream(table)
    # then
    assert outcome.rollback_error is None
    assert outcome.broken is False
    assert outcome.committed == []


@DRAINS_STREAMS_ONLY
async def test_a_raw_pin_s_next_statement_after_that_rollback_fails_on_the_mysql_family(table):
    # when
    outcome = await raw_pin_after_a_rollback_with_an_open_stream(table)
    # then
    assert type(outcome.next_error) is InterfaceError


@CLOSES_CURSORS_ONLY
async def test_a_raw_pin_s_next_statement_after_that_rollback_runs_on_a_closing_backend(table):
    # when
    outcome = await raw_pin_after_a_rollback_with_an_open_stream(table)
    # then
    assert outcome.next_error is None


@DRAINS_STREAMS_ONLY
async def test_a_raw_pin_exit_cancelled_while_another_task_drains_ends_at_once(single_pool):
    # when
    outcome = await pin_exit_cancelled_while_another_task_closes(single_pool)
    # then
    assert type(outcome.error) is asyncio.CancelledError
    assert outcome.elapsed < 0.5  # the other task's drain takes about 5 s


@DRAINS_STREAMS_ONLY
async def test_a_raw_pin_exit_cancelled_while_another_task_drains_ends_that_task_s_close(
    single_pool,
):
    # when
    outcome = await pin_exit_cancelled_while_another_task_closes(single_pool)
    # then
    assert outcome.closer_error is None
    assert outcome.closer_elapsed < 1.0


@DRAINS_STREAMS_ONLY
async def test_a_raw_pin_exit_cancelled_while_another_task_drains_drops_the_connection(
    single_pool,
):
    # when
    outcome = await pin_exit_cancelled_while_another_task_closes(single_pool)
    # then
    assert outcome.same_connection is False
    assert outcome.aborts == 1  # no COM_QUIT while the other task reads
    assert outcome.committed == []


# --------------------------------------------------------------------------- nothing to drain
@NO_SAVEPOINT_EXITS
async def test_an_exit_without_a_savepoint_to_roll_back_to_does_not_drain(
    single_pool, how, error_type
):
    # when
    outcome = await exit_without_a_savepoint_to_drain(single_pool, how=how)
    # then
    assert type(outcome.error) is error_type
    assert outcome.elapsed < 1.0
    assert outcome.controls == ["BEGIN", "ROLLBACK"]
    assert outcome.committed == []


async def test_a_marked_block_with_an_open_stream_raises_the_marked_exit_error(single_pool):
    # when
    outcome = await exit_without_a_savepoint_to_drain(single_pool, how="marked")
    # then
    assert str(outcome.error) == MARKED_EXIT_MESSAGE


@DRAINS_STREAMS_ONLY
@pytest.mark.parametrize("how", ["nosp-cancel", "marked"])
async def test_the_mysql_family_drops_the_stream_at_the_outermost_rollback(single_pool, how):
    # when
    outcome = await exit_without_a_savepoint_to_drain(single_pool, how=how)
    # then
    assert outcome.same_connection is False


@CLOSES_CURSORS_ONLY
@pytest.mark.parametrize("how", ["nosp-cancel", "marked"])
async def test_a_closing_backend_closes_the_cursor_and_keeps_the_connection(single_pool, how):
    # when
    outcome = await exit_without_a_savepoint_to_drain(single_pool, how=how)
    # then
    assert outcome.same_connection is True


# ------------------------------------------------------------------------- a quiet drain cut short
QUIET_DRAIN_STATES = pytest.mark.parametrize(
    "after_ddl", [False, True], ids=["begin", "autocommit-off"]
)


@DRAINS_STREAMS_ONLY
@pytest.mark.parametrize(
    ("after_ddl", "expected"), [(False, []), (True, ["a"])], ids=["begin", "autocommit-off"]
)
async def test_a_deadlock_during_a_quiet_drain_commits_nothing_more(
    single_pool, after_ddl, expected
):
    # when
    outcome = await quiet_drain_cut_by_the_server(
        single_pool, ending="deadlock", after_ddl=after_ddl
    )
    # then
    assert outcome.controls == ["BEGIN"]  # no COMMIT of what came after the lost transaction
    assert outcome.committed == expected  # the DDL itself committed `a`


@DRAINS_STREAMS_ONLY
@QUIET_DRAIN_STATES
async def test_a_deadlock_during_a_quiet_drain_raises_the_marked_exit_error(single_pool, after_ddl):
    # when
    outcome = await quiet_drain_cut_by_the_server(
        single_pool, ending="deadlock", after_ddl=after_ddl
    )
    # then
    assert type(outcome.error) is TransactionManagementError
    assert str(outcome.error) == MARKED_EXIT_MESSAGE


@DRAINS_STREAMS_ONLY
@QUIET_DRAIN_STATES
async def test_a_deadlock_during_a_quiet_drain_refuses_the_block_s_next_statement(
    single_pool, after_ddl
):
    # when
    outcome = await quiet_drain_cut_by_the_server(
        single_pool, ending="deadlock", after_ddl=after_ddl
    )
    # then
    assert type(outcome.body_error) is ScenarioError  # the handled body error stays the body's
    assert type(outcome.next_error) is TransactionManagementError
    assert BROKEN in str(outcome.next_error)


@DRAINS_STREAMS_ONLY
@QUIET_DRAIN_STATES
async def test_a_deadlock_during_a_quiet_drain_is_named_on_the_block_s_error(
    single_pool, after_ddl
):
    # when
    outcome = await quiet_drain_cut_by_the_server(
        single_pool, ending="deadlock", after_ddl=after_ddl
    )
    # then
    assert BROKEN_BY_THE_DRAIN in " ".join(outcome.notes)


@DRAINS_STREAMS_ONLY
@QUIET_DRAIN_STATES
async def test_a_deadlock_during_a_quiet_drain_discards_the_connection(single_pool, after_ddl):
    # when
    outcome = await quiet_drain_cut_by_the_server(
        single_pool, ending="deadlock", after_ddl=after_ddl
    )
    # then
    assert outcome.same_connection is False


@DRAINS_STREAMS_ONLY
async def test_the_other_session_of_the_deadlock_gets_its_row(single_pool):
    # when
    outcome = await quiet_drain_cut_by_the_server(single_pool, ending="deadlock", after_ddl=False)
    # then
    assert outcome.waiter_rows == [("k1",)]


@DRAINS_STREAMS_ONLY
async def test_the_deadlock_scenario_raises_a_failing_waiter_s_error_at_once(single_pool):
    # when
    outcome = await quiet_drain_cut_by_the_server(
        single_pool, ending="deadlock", after_ddl=False, waiter_sql="SELEC 'not a statement'"
    )
    # then: the waiter's own error, not a timeout of the wait for the deadlock
    assert type(outcome.waiter_error).__name__ == "ProgrammingError"
    assert outcome.error is outcome.waiter_error
    assert outcome.elapsed < 5.0


@DRAINS_STREAMS_ONLY
@pytest.mark.parametrize(
    ("ending", "after_ddl", "c_after_the_stream", "state"),
    [
        pytest.param("deadlock", False, False, (1, True, False), id="deadlock-begin"),
        pytest.param("deadlock", True, False, (0, True, False), id="deadlock-autocommit-off"),
        pytest.param("time-limit", False, False, (1, True, False), id="time-limit-begin"),
        pytest.param("time-limit", True, False, (0, True, False), id="time-limit-autocommit-off"),
        pytest.param("time-limit", True, True, (0, False, False), id="time-limit-right-after-ddl"),
        pytest.param("lock-wait-limit", False, False, (1, True, True), id="lock-wait-limit-begin"),
    ],
)
async def test_a_quiet_drain_scenario_runs_in_the_session_state_it_names(
    single_pool, ending, after_ddl, c_after_the_stream, state
):
    # when
    outcome = await quiet_drain_cut_by_the_server(
        single_pool, ending=ending, after_ddl=after_ddl, c_after_the_stream=c_after_the_stream
    )
    # then: BEGIN keeps autocommit on, after DDL it is off; right after DDL no statement has
    # opened the server's transaction yet when the stream starts; only the lock-wait drain waits
    # for a row lock
    assert (outcome.autocommit, outcome.server_transaction, outcome.lock_waited) == state


@DRAINS_STREAMS_ONLY
@pytest.mark.parametrize(
    ("after_ddl", "expected"),
    [(False, ["a", "b"]), (True, ["a", "b", "c"])],
    ids=["begin", "autocommit-off"],
)
async def test_a_time_limit_during_a_quiet_drain_keeps_the_transaction(
    single_pool, after_ddl, expected
):
    # when
    outcome = await quiet_drain_cut_by_the_server(
        single_pool, ending="time-limit", after_ddl=after_ddl
    )
    # then
    assert (outcome.error, outcome.next_error) == (None, None)
    assert outcome.controls == ["BEGIN", "COMMIT"]
    assert outcome.committed == expected


@DRAINS_STREAMS_ONLY
async def test_a_time_limit_ending_a_quiet_drain_right_after_ddl_keeps_the_connection(single_pool):
    # when: the stream is the first statement that touches a table after the DDL (the server's
    # status flag is stale)
    outcome = await quiet_drain_cut_by_the_server(
        single_pool, ending="time-limit", after_ddl=True, c_after_the_stream=True
    )
    # then
    assert outcome.same_connection is True


@DRAINS_STREAMS_ONLY
async def test_a_time_limit_ending_a_quiet_drain_right_after_ddl_keeps_the_transaction(
    single_pool,
):
    # when: the stream is the first statement that touches a table after the DDL (the server's
    # status flag is stale)
    outcome = await quiet_drain_cut_by_the_server(
        single_pool, ending="time-limit", after_ddl=True, c_after_the_stream=True
    )
    # then
    assert (outcome.error, outcome.next_error) == (None, None)
    assert outcome.committed == ["a", "b", "c"]


@DRAINS_STREAMS_ONLY
async def test_a_time_limit_ending_a_quiet_drain_s_lock_wait_keeps_the_transaction(single_pool):
    # when: the drain waits for a row lock the other session holds until the limit cuts it
    outcome = await quiet_drain_cut_by_the_server(
        single_pool, ending="lock-wait-limit", after_ddl=False
    )
    # then: 3024 / 1969, listed: the block goes on and commits
    assert (outcome.error, outcome.next_error) == (None, None)
    assert outcome.committed == ["a", "b"]


@DRAINS_STREAMS_ONLY
async def test_a_time_limit_ending_a_quiet_drain_s_lock_wait_keeps_the_connection(single_pool):
    # when
    outcome = await quiet_drain_cut_by_the_server(
        single_pool, ending="lock-wait-limit", after_ddl=False
    )
    # then
    assert outcome.same_connection is True


@DRAINS_STREAMS_ONLY
@QUIET_DRAIN_STATES
async def test_a_time_limit_during_a_quiet_drain_keeps_the_connection(single_pool, after_ddl):
    # when
    outcome = await quiet_drain_cut_by_the_server(
        single_pool, ending="time-limit", after_ddl=after_ddl
    )
    # then
    assert outcome.same_connection is True

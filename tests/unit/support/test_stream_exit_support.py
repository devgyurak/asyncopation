"""The stream-exit test helpers record what they claim: `captured_logs` keeps a logger's records
and tells a record emitted by a loop callback (a timer) from one emitted in a task;
`record_controls` records, per transaction-control call, the open streams and whether a held
close was released, and marks the ROLLBACK; the wire spies, the cancellation and loop helpers, the
chain lookup, the closing task and the drain SQL / bounds do what their callers rely on."""

import logging

import pytest

from tests.support.live_backend import LOWERED_BOUND, series_sql
from tests.support.stream_support_probes import (
    a_closing_task_left_running,
    cancelling_after_a_swallowed_cancellation,
    chain_lookups,
    controls_recorded_for_begin_and_rollback,
    debug_records_and_level,
    interrupted_sql_on,
    lowered_bounds_on_the_mysql_family,
    paced_sql_on,
    records_from_a_task_and_from_a_timer,
    where_a_cancelled_task_is_after_yielding,
    wire_spies_on_a_fake_connection,
)


async def test_captured_logs_tells_a_timer_record_from_a_task_record():
    # when
    in_task = await records_from_a_task_and_from_a_timer()
    # then
    assert in_task == {"task": True, "timer": False}


async def test_record_controls_records_open_streams_and_the_held_close_and_marks_the_rollback():
    # when
    outcome = await controls_recorded_for_begin_and_rollback()
    # then
    assert outcome.seen == [(0, False), (1, False)]
    assert outcome.passed_after_begin is False
    assert outcome.passed_after_rollback is True
    assert outcome.failure is None


async def test_the_wire_spies_count_and_still_call_the_connection():
    # when
    outcome = await wire_spies_on_a_fake_connection()
    # then
    assert (outcome.writes, outcome.aborts) == ([3, 2], [1])
    assert (outcome.written, outcome.aborted) == ([b"abc", b"de"], 1)


async def test_a_swallowed_cancellation_leaves_the_task_cancelling():
    # when
    cancelling, ended_normally = await cancelling_after_a_swallowed_cancellation()
    # then
    assert (cancelling, ended_normally) == (1, True)


async def test_yielding_to_the_loop_lets_a_cancelled_task_reach_its_next_wait():
    # when
    steps = await where_a_cancelled_task_is_after_yielding()
    # then
    assert steps == ["handled"]


def test_in_chain_follows_cause_and_context_only():
    # when
    found = chain_lookups()
    # then
    assert found == (True, True, False)


async def test_a_closing_task_is_cancelled_and_awaited_when_the_block_fails():
    # when
    cancelled, done = await a_closing_task_left_running()
    # then
    assert (cancelled, done) == (True, True)


@pytest.mark.parametrize(
    ("mysql_family", "expected"),
    [
        (True, f"SLEEP(0.5) FROM ({series_sql(3)}) AS s"),
        (False, "pg_sleep(0.5) FROM generate_series(1, 3) AS n"),
    ],
    ids=["mysql-family", "postgresql"],
)
def test_paced_rows_sql_pauses_before_each_of_its_rows(monkeypatch, mysql_family, expected):
    # when
    sql = paced_sql_on(monkeypatch, mysql_family=mysql_family)
    # then
    assert sql.endswith(expected)


def test_lower_drain_bounds_lowers_the_executor_wait_and_the_driver_bound(monkeypatch):
    # when
    bounds = lowered_bounds_on_the_mysql_family(monkeypatch)
    # then
    assert bounds == (LOWERED_BOUND, LOWERED_BOUND)


@pytest.mark.parametrize(
    ("vendor", "expected"),
    [
        ("mysql", "SELECT /*+ MAX_EXECUTION_TIME(700) */ n FROM t"),
        ("mariadb", "SET STATEMENT max_statement_time=0.7 FOR SELECT n FROM t"),
    ],
)
def test_interrupted_sql_adds_the_server_s_time_limit(monkeypatch, vendor, expected):
    # when
    sql = interrupted_sql_on(monkeypatch, vendor)
    # then
    assert sql == expected


def test_interrupted_sql_refuses_postgresql(monkeypatch):
    # when
    outcome = interrupted_sql_on(monkeypatch, "postgresql")
    # then
    assert type(outcome) is ValueError


def test_captured_logs_keeps_debug_records_of_child_loggers_and_restores_the_level():
    # when
    messages, inside, after = debug_records_and_level()
    # then
    assert messages == ["detail"]
    assert (inside, after) == (logging.DEBUG, logging.NOTSET)

"""`drive_scripted` (tests/support/engine/writes.py), the runner-less driver of the write core unit
tests, answers a core as `run_core` does over the recording driver: the same result and the same
statements in the same order; a script that does not fit the core is refused."""

import pytest

from asyncopation.engine.write import raw_delete_core
from tests.support.engine.write_runs import SCRIPTS, drive_both_ways
from tests.support.engine.writes import UnusedAnswers, books_over, drive_scripted


@pytest.mark.parametrize("name", sorted(SCRIPTS))
async def test_drive_scripted_returns_what_run_core_returns(compile_env, name):
    # when
    driven = await drive_both_ways(compile_env, name)
    # then
    assert driven.scripted.result == driven.run_core.result


@pytest.mark.parametrize("name", sorted(SCRIPTS))
async def test_drive_scripted_executes_the_statements_run_core_executes(compile_env, name):
    # when
    driven = await drive_both_ways(compile_env, name)
    # then
    assert driven.scripted.executed == driven.run_core.executed


def test_drive_scripted_refuses_answers_the_core_left_over(alias):
    # when / then
    with pytest.raises(UnusedAnswers):
        drive_scripted(raw_delete_core(books_over(alias)), alias, [4, 5])


def test_drive_scripted_records_the_error_when_the_core_runs_out_of_answers(alias):
    # when
    trace = drive_scripted(raw_delete_core(books_over(alias)), alias)
    # then
    assert type(trace.error).__name__ == "NoScriptedAnswer"

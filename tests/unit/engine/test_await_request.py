"""The ``Await`` request (ADR-0023 Decision 6): code of the project between two statements of a core."""

import pytest

from tests.support.engine.awaiting import (
    RUNNERS,
    Seen,
    awaiting,
    cancelled_while_awaiting,
    cancelled_without_a_connection,
    failing,
    what_the_code_sees,
)


@pytest.mark.parametrize("runner", list(RUNNERS))
async def test_the_code_runs_in_the_task_of_the_run_and_outside_any_scope(compile_env, runner):
    # when
    seen = await what_the_code_sees(RUNNERS[runner])
    # then
    assert seen == Seen(same_task=True, compiling=False, pinned=False)
    assert compile_env.default.kinds() == []


async def test_the_code_uses_the_connection_of_the_block(compile_env):
    # when
    seen = await what_the_code_sees(RUNNERS["run_core"], block=True)
    # then
    assert seen == Seen(same_task=True, compiling=False, pinned=True)
    assert compile_env.default.kinds() == ["begin", "commit"]


@pytest.mark.parametrize("runner", list(RUNNERS))
async def test_an_error_of_the_code_is_thrown_into_the_core(compile_env, runner):
    # given
    log = []
    # when
    result = await RUNNERS[runner](awaiting(failing, log))
    # then
    assert (result, log) == ("handled", ["the code failed", "closed"])


async def test_a_cancellation_in_the_code_closes_the_core_and_rolls_the_block_back(compile_env):
    # given
    log = []
    # when
    statements = await cancelled_while_awaiting(compile_env, log)
    # then
    assert statements == ["begin", "rollback"]
    assert log == ["closed", True]


async def test_a_cancellation_closes_the_core_that_holds_no_connection(compile_env):
    # given
    log = []
    # when
    await cancelled_without_a_connection(log)
    # then
    assert log == ["closed", True]
    assert compile_env.default.kinds() == []

"""The throw / close / note contract shared by every core loop: `engine.runner.run_core`,
`engine.runner.run_scopeless_core` and `transaction.atomic.drive` (ADR-0007 Decision 1 amendment,
ADR-0011 Decision 3). The table and the
loop adapters live in `tests/support/runner_contract.py`."""

import pytest

from tests.support.runner_contract import (
    CASE_PARAMS,
    LOOP_PARAMS,
    contract_loop_names,
    existing_loop_names,
    run_case,
)


@pytest.mark.parametrize("case", CASE_PARAMS)
@pytest.mark.parametrize("loop", LOOP_PARAMS)
async def test_every_core_loop_keeps_the_throw_close_note_contract(compile_env, loop, case):
    # when
    outcome = await run_case(loop, case, compile_env)
    # then
    assert outcome == case.expected


def test_the_contract_runs_against_every_core_loop_that_exists():
    # when
    existing = existing_loop_names()
    # then: every loop has a `Loop` adapter in LOOPS
    assert existing == contract_loop_names()

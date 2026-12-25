"""`enter_core`: the port of `Atomic.__enter__` (ADR-0011 Decisions 4 and 5), over a scripted loop."""

import pytest
from django.db import DatabaseError

from asyncopation.transaction.core import (
    AtomicState,
    Block,
    _Begin,
    _SavepointCreate,
    enter_core,
)
from tests.support.transaction.unit_script import (
    enter_twice,
    hook_entry,
    nested,
    open_blocks,
    outermost,
    run_scripted,
    shape,
)


def test_enter_core_of_the_outermost_block_begins():
    # given
    state = AtomicState()
    # when
    run = run_scripted(enter_core(state, Block(), broken=False))
    # then
    assert run.requests == [_Begin()]


def test_enter_core_of_the_outermost_block_appends_the_block():
    # given
    state = AtomicState()
    block = Block()
    # when
    run_scripted(enter_core(state, block, broken=False))
    # then
    assert state.atomic_blocks == [block]


def test_enter_core_of_the_outermost_block_resets_the_state():
    # given
    state = AtomicState(
        needs_rollback=True,
        rollback_exc=ValueError("old"),
        savepoint_ids=["s_x9"],
        committed=True,
        run_on_commit=[hook_entry(set(), "old")],
    )
    # when
    run_scripted(enter_core(state, Block(), broken=False))
    # then
    assert (
        state.needs_rollback,
        state.rollback_exc,
        state.savepoint_ids,
        state.committed,
        state.run_on_commit,
    ) == (False, None, [], False, [])


def test_enter_core_of_a_nested_block_creates_a_savepoint():
    # given
    state = open_blocks(1)
    # when
    run = run_scripted(enter_core(state, Block(), broken=False))
    # then
    assert run.requests == [_SavepointCreate("s_x1")]
    assert state.savepoint_ids == ["s_x1"]


def test_enter_core_of_a_nested_block_appends_the_block():
    # given
    state = open_blocks(1)
    block = Block()
    # when
    run_scripted(enter_core(state, block, broken=False))
    # then
    assert len(state.atomic_blocks) == 2
    assert state.atomic_blocks[-1] is block


def test_enter_core_numbers_the_savepoints_of_one_transaction():
    # given
    state = open_blocks(1)
    # when
    requests = enter_twice(state)
    # then
    assert requests == [_SavepointCreate("s_x1"), _SavepointCreate("s_x2")]
    assert state.savepoint_ids == ["s_x1", "s_x2"]


def test_enter_core_of_a_nested_block_without_savepoint_sends_nothing_and_records_none():
    # given
    state = open_blocks(1)
    # when
    run = run_scripted(enter_core(state, Block(savepoint=False), broken=False))
    # then
    assert run.requests == []
    assert state.savepoint_ids == [None]


def test_enter_core_inside_a_marked_transaction_sends_no_savepoint():
    # given
    state = outermost(needs_rollback=True, rollback_exc=ValueError("inner failed"))
    # when
    run = run_scripted(enter_core(state, Block(), broken=False))
    # then
    assert run.requests == []
    assert state.savepoint_ids == [None]


def test_enter_core_inside_a_broken_transaction_sends_no_savepoint():
    # given
    state = open_blocks(1)
    # when
    run = run_scripted(enter_core(state, Block(), broken=True))
    # then
    assert run.requests == []
    assert state.savepoint_ids == [None]


def test_enter_core_inside_a_marked_transaction_keeps_the_mark():
    # given
    cause = ValueError("inner failed")
    state = outermost(needs_rollback=True, rollback_exc=cause)
    # when
    run_scripted(enter_core(state, Block(), broken=False))
    # then
    assert (state.needs_rollback, state.rollback_exc) == (True, cause)


def test_enter_core_propagates_a_failed_begin():
    # given
    failure = DatabaseError("begin failed")
    # when
    run = run_scripted(enter_core(AtomicState(), Block(), broken=False), {0: failure})
    # then
    assert run.error is failure


def test_enter_core_with_a_failed_begin_appends_no_block():
    # given
    state = AtomicState()
    # when
    run_scripted(enter_core(state, Block(), broken=False), {0: DatabaseError("begin failed")})
    # then
    assert shape(state) == (0, 0)


def test_enter_core_propagates_a_failed_savepoint():
    # given
    failure = DatabaseError("savepoint failed")
    # when
    run = run_scripted(enter_core(open_blocks(1), Block(), broken=False), {0: failure})
    # then
    assert run.error is failure


def test_enter_core_with_a_failed_savepoint_leaves_blocks_and_savepoints_unchanged():
    # given
    state = open_blocks(1)
    # when
    run_scripted(enter_core(state, Block(), broken=False), {0: DatabaseError("savepoint failed")})
    # then
    assert shape(state) == (1, 0)


@pytest.mark.parametrize(
    "state",
    [
        pytest.param(open_blocks(1), id="healthy"),
        pytest.param(nested("s_x1"), id="inside-a-savepoint"),
    ],
)
def test_enter_core_of_a_nested_block_does_not_begin(state):
    # when
    run = run_scripted(enter_core(state, Block(), broken=False))
    # then
    assert _Begin() not in run.requests

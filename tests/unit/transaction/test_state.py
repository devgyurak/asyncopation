"""`AtomicState`: the per-transaction state of `async_atomic` (ADR-0011 Decisions 4, 8, 10) and the
durable check of `Atomic.__enter__` (Decision 5)."""

import pytest

from asyncopation.transaction.core import DURABLE_MESSAGE, AtomicState, Block
from tests.support.transaction.unit_script import (
    check_durable_error,
    hook_entry,
    hook_names,
    named_hook,
    open_blocks,
)


def test_new_savepoint_id_starts_at_s_x1():
    # given
    state = AtomicState()
    # when
    sid = state.new_savepoint_id()
    # then
    assert sid == "s_x1"


def test_new_savepoint_id_counts_up_within_one_transaction():
    # given
    state = AtomicState()
    state.new_savepoint_id()
    # when
    sid = state.new_savepoint_id()
    # then
    assert sid == "s_x2"


def test_new_savepoint_id_of_another_transaction_starts_again_at_s_x1():
    # given
    AtomicState().new_savepoint_id()
    # when
    sid = AtomicState().new_savepoint_id()
    # then
    assert sid == "s_x1"


def test_mark_for_rollback_sets_the_flag_and_the_exception():
    # given
    state = AtomicState()
    cause = ValueError("inner failed")
    # when
    state.mark_for_rollback(cause)
    # then
    assert (state.needs_rollback, state.rollback_exc) == (True, cause)


def test_clear_rollback_resets_the_flag_and_the_exception():
    # given
    state = AtomicState(needs_rollback=True, rollback_exc=ValueError("inner failed"))
    # when
    state.clear_rollback()
    # then
    assert (state.needs_rollback, state.rollback_exc) == (False, None)


def test_add_hook_stores_the_open_savepoints_the_callback_and_robust():
    # given
    state = AtomicState(atomic_blocks=[Block(), Block(), Block()], savepoint_ids=["s_x1", None])
    func = named_hook("hook")
    # when
    state.add_hook(func, True)
    # then
    assert state.run_on_commit == [({"s_x1", None}, func, True)]


def test_add_hook_takes_a_copy_of_the_open_savepoints():
    # given
    state = AtomicState(atomic_blocks=[Block(), Block()], savepoint_ids=["s_x1"])
    state.add_hook(named_hook("hook"), False)
    # when
    state.savepoint_ids.append("s_x2")
    # then
    assert state.run_on_commit[0][0] == {"s_x1"}


def test_add_hook_appends_in_registration_order():
    # given
    state = open_blocks(1)
    # when
    state.add_hook(named_hook("a"), False)
    state.add_hook(named_hook("b"), False)
    # then
    assert hook_names(state) == ["a", "b"]


def test_drop_hooks_of_removes_every_hook_registered_under_the_savepoint():
    # given
    state = AtomicState(
        run_on_commit=[
            hook_entry(set(), "outer"),
            hook_entry({"s_x1"}, "first"),
            hook_entry({"s_x1", "s_x2"}, "deeper"),
            hook_entry({"s_x3"}, "sibling"),
        ]
    )
    # when
    state.drop_hooks_of("s_x1")
    # then
    assert hook_names(state) == ["outer", "sibling"]


def test_take_hooks_returns_the_hooks_in_order():
    # given
    first, second = hook_entry(set(), "a"), hook_entry(set(), "b")
    state = AtomicState(run_on_commit=[first, second])
    # when
    taken = state.take_hooks()
    # then
    assert taken == [first, second]


def test_take_hooks_empties_the_list():
    # given
    state = AtomicState(run_on_commit=[hook_entry(set(), "a")])
    # when
    state.take_hooks()
    # then
    assert state.run_on_commit == []


@pytest.mark.parametrize(
    "state",
    [pytest.param(None, id="no-state"), pytest.param(AtomicState(), id="no-open-block")],
)
def test_check_durable_passes_outside_any_block(state):
    # when
    error = check_durable_error(state, True)
    # then
    assert error is None


def test_check_durable_refuses_a_durable_block_inside_another_with_djangos_message():
    # when
    error = check_durable_error(open_blocks(1), True)
    # then
    assert type(error) is RuntimeError
    assert str(error) == DURABLE_MESSAGE


@pytest.mark.parametrize("blocks", [0, 1, 2])
def test_check_durable_never_refuses_a_block_that_is_not_durable(blocks):
    # when
    error = check_durable_error(open_blocks(blocks), False)
    # then
    assert error is None

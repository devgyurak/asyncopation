"""`exit_core`: the port of `Atomic.__exit__` (ADR-0011 Decisions 6-9), over a scripted loop."""

import pytest
from django.db import DatabaseError, Error, IntegrityError, InterfaceError, OperationalError

from asyncopation import ConcurrentQueryError
from asyncopation.transaction.core import (
    MISORDERED_EXIT_MESSAGE,
    Block,
    ExitResult,
    _Commit,
    _Rollback,
    _SavepointRelease,
    _SavepointRollback,
    exit_core,
)
from tests.support.transaction.unit_script import (
    exit_innermost,
    hook_entry,
    hook_names,
    named_hook,
    nested,
    open_blocks,
    outermost,
    run_scripted,
    shape,
)

# -- broken (Django's closed_in_transaction) ---------------------------------------------------


@pytest.mark.parametrize(
    ("state", "exc"),
    [
        pytest.param(outermost(), None, id="outermost-normal"),
        pytest.param(outermost(), ValueError("block failed"), id="outermost-exception"),
        pytest.param(nested("s_x1"), None, id="nested-sid-normal"),
        pytest.param(nested("s_x1"), ValueError("block failed"), id="nested-sid-exception"),
        pytest.param(nested(None), None, id="nested-none-normal"),
        pytest.param(nested(None), ValueError("block failed"), id="nested-none-exception"),
    ],
)
def test_exit_core_of_a_broken_transaction_sends_nothing(state, exc):
    # when
    run = run_scripted(exit_innermost(state, exc, broken=True))
    # then
    assert run.requests == []


@pytest.mark.parametrize(
    ("state", "exc", "expected"),
    [
        pytest.param(outermost(), None, ExitResult(True, True, None), id="outermost-normal"),
        pytest.param(
            outermost(), ValueError("x"), ExitResult(True, False, None), id="outermost-exception"
        ),
        pytest.param(nested("s_x1"), None, ExitResult(False, True, None), id="nested-normal"),
        pytest.param(
            nested("s_x1"), ValueError("x"), ExitResult(False, False, None), id="nested-exception"
        ),
        pytest.param(
            nested(None),
            ValueError("x"),
            ExitResult(False, False, None),
            id="nested-none-exception",
        ),
        pytest.param(
            outermost(needs_rollback=True, rollback_exc=ValueError("marked")),
            None,
            ExitResult(True, True, None),
            id="outermost-normal-rollback-exc-set",
        ),
        pytest.param(
            nested("s_x1", needs_rollback=True, rollback_exc=ValueError("marked")),
            None,
            ExitResult(False, True, None),
            id="nested-normal-rollback-exc-set",
        ),
    ],
)
def test_exit_core_of_a_broken_transaction_reports_a_marked_exit_only_without_exception(
    state, exc, expected
):
    # when
    run = run_scripted(exit_innermost(state, exc, broken=True))
    # then
    assert run.result == expected


# -- outermost, normal exit --------------------------------------------------------------------


def test_exit_core_of_the_outermost_block_commits():
    # given
    state = outermost()
    # when
    run = run_scripted(exit_innermost(state, None, broken=False))
    # then
    assert run.requests == [_Commit()]
    assert run.result == ExitResult(outermost=True, marked_exit=False, cause=None)


def test_exit_core_sets_committed_once_the_commit_returned():
    # given
    state = outermost()
    # when
    run_scripted(exit_innermost(state, None, broken=False))
    # then
    assert state.committed is True


def test_exit_core_rolls_back_and_reraises_a_failed_commit():
    # given
    state = outermost()
    failure = IntegrityError("deferred constraint")
    # when
    run = run_scripted(exit_innermost(state, None, broken=False), {0: failure})
    # then
    assert run.requests == [_Commit(), _Rollback()]
    assert run.error is failure


def test_exit_core_sends_nothing_after_a_commit_that_fails_with_an_interface_error():
    # given: no `DatabaseError`, as when python-oracledb has lost the connection
    state = outermost()
    failure = InterfaceError("not connected")
    # when
    run = run_scripted(exit_innermost(state, None, broken=False), {0: failure})
    # then
    assert run.requests == [_Commit()]
    assert run.error is failure


def test_exit_core_does_not_set_committed_after_a_failed_commit():
    # given
    state = outermost()
    # when
    run_scripted(exit_innermost(state, None, broken=False), {0: DatabaseError("commit failed")})
    # then
    assert state.committed is False


def test_exit_core_keeps_the_commit_error_when_the_rollback_after_it_fails():
    # given
    failure = DatabaseError("commit failed")
    failures = {0: failure, 1: OperationalError("rollback failed")}
    # when
    run = run_scripted(exit_innermost(outermost(), None, broken=False), failures)
    # then
    assert run.error is failure


# -- outermost, exception or marked ------------------------------------------------------------


def test_exit_core_of_the_outermost_block_with_an_exception_rolls_back():
    # when
    run = run_scripted(exit_innermost(outermost(), ValueError("block failed"), broken=False))
    # then
    assert run.requests == [_Rollback()]
    assert run.result == ExitResult(outermost=True, marked_exit=False, cause=None)


def test_exit_core_of_the_outermost_rollback_drops_every_hook():
    # given
    state = outermost(run_on_commit=[hook_entry(set(), "a"), hook_entry({"s_x1"}, "b")])
    # when
    run_scripted(exit_innermost(state, ValueError("block failed"), broken=False))
    # then
    assert state.run_on_commit == []


def test_exit_core_of_the_outermost_rollback_clears_the_mark():
    # given
    state = outermost(needs_rollback=True, rollback_exc=ValueError("inner failed"))
    # when
    run_scripted(exit_innermost(state, ValueError("block failed"), broken=False))
    # then
    assert (state.needs_rollback, state.rollback_exc) == (False, None)


def test_exit_core_swallows_a_failed_outermost_rollback():
    # when
    run = run_scripted(
        exit_innermost(outermost(), ValueError("block failed"), broken=False),
        {0: Error("rollback failed")},
    )
    # then
    assert run.error is None
    assert run.result == ExitResult(outermost=True, marked_exit=False, cause=None)


def test_exit_core_of_a_marked_outermost_block_without_exception_rolls_back():
    # given
    cause = ValueError("inner failed")
    state = outermost(needs_rollback=True, rollback_exc=cause)
    # when
    run = run_scripted(exit_innermost(state, None, broken=False))
    # then
    assert run.requests == [_Rollback()]
    assert run.result == ExitResult(outermost=True, marked_exit=True, cause=cause)


def test_exit_core_of_a_marked_outermost_block_does_not_set_committed():
    # given
    state = outermost(needs_rollback=True, rollback_exc=ValueError("inner failed"))
    # when
    run_scripted(exit_innermost(state, None, broken=False))
    # then
    assert state.committed is False


# -- nested with a savepoint, normal exit ------------------------------------------------------


def test_exit_core_of_a_nested_block_releases_its_savepoint():
    # when
    run = run_scripted(exit_innermost(nested("s_x1"), None, broken=False))
    # then
    assert run.requests == [_SavepointRelease("s_x1")]
    assert run.result == ExitResult(outermost=False, marked_exit=False, cause=None)


def test_exit_core_of_a_released_savepoint_keeps_its_hooks():
    # given
    state = nested("s_x1", run_on_commit=[hook_entry({"s_x1"}, "a")])
    # when
    run_scripted(exit_innermost(state, None, broken=False))
    # then
    assert hook_names(state) == ["a"]


def test_exit_core_recovers_a_failed_release_with_rollback_to_and_release():
    # when
    run = run_scripted(
        exit_innermost(nested("s_x1"), None, broken=False), {0: DatabaseError("release failed")}
    )
    # then
    assert run.requests == [
        _SavepointRelease("s_x1"),
        _SavepointRollback("s_x1"),
        _SavepointRelease("s_x1"),
    ]


def test_exit_core_reraises_the_first_release_error_after_recovering():
    # given
    failure = DatabaseError("release failed")
    # when
    run = run_scripted(exit_innermost(nested("s_x1"), None, broken=False), {0: failure})
    # then
    assert run.error is failure


def test_exit_core_drops_the_hooks_of_a_savepoint_recovered_after_a_failed_release():
    # given
    state = nested(
        "s_x1", run_on_commit=[hook_entry(set(), "outer"), hook_entry({"s_x1"}, "inner")]
    )
    # when
    run_scripted(exit_innermost(state, None, broken=False), {0: DatabaseError("release failed")})
    # then
    assert hook_names(state) == ["outer"]


def test_exit_core_leaves_the_transaction_unmarked_after_a_recovered_release():
    # given
    state = nested("s_x1")
    # when
    run_scripted(exit_innermost(state, None, broken=False), {0: DatabaseError("release failed")})
    # then
    assert (state.needs_rollback, state.rollback_exc) == (False, None)


def test_exit_core_marks_the_transaction_when_the_recovery_rollback_to_fails():
    # given
    state = nested("s_x1", run_on_commit=[hook_entry({"s_x1"}, "inner")])
    first, recovery = DatabaseError("release failed"), OperationalError("rollback to failed")
    # when
    run = run_scripted(exit_innermost(state, None, broken=False), {0: first, 1: recovery})
    # then
    assert run.requests == [_SavepointRelease("s_x1"), _SavepointRollback("s_x1")]
    assert run.error is first
    assert (state.needs_rollback, state.rollback_exc) == (True, recovery)
    assert hook_names(state) == ["inner"]


def test_exit_core_marks_the_transaction_when_the_second_release_fails():
    # given
    state = nested("s_x1", run_on_commit=[hook_entry({"s_x1"}, "inner")])
    first, second = DatabaseError("release failed"), OperationalError("second release failed")
    # when
    run = run_scripted(exit_innermost(state, None, broken=False), {0: first, 2: second})
    # then
    assert run.error is first
    assert (state.needs_rollback, state.rollback_exc) == (True, second)
    assert state.run_on_commit == []


# -- nested with a savepoint, exception or marked ----------------------------------------------


def test_exit_core_of_a_nested_block_with_an_exception_rolls_back_to_and_releases():
    # when
    run = run_scripted(exit_innermost(nested("s_x1"), ValueError("block failed"), broken=False))
    # then
    assert run.requests == [_SavepointRollback("s_x1"), _SavepointRelease("s_x1")]
    assert run.result == ExitResult(outermost=False, marked_exit=False, cause=None)


def test_exit_core_drops_the_hooks_of_a_rolled_back_savepoint():
    # given
    state = nested(
        "s_x1", run_on_commit=[hook_entry(set(), "outer"), hook_entry({"s_x1"}, "inner")]
    )
    # when
    run_scripted(exit_innermost(state, ValueError("block failed"), broken=False))
    # then
    assert hook_names(state) == ["outer"]


def test_exit_core_clears_the_mark_after_a_savepoint_rollback():
    # given
    state = nested("s_x1", needs_rollback=True, rollback_exc=ValueError("inner failed"))
    # when
    run_scripted(exit_innermost(state, ValueError("block failed"), broken=False))
    # then
    assert (state.needs_rollback, state.rollback_exc) == (False, None)


def test_exit_core_marks_and_swallows_a_failed_rollback_to():
    # given
    state = nested("s_x1", run_on_commit=[hook_entry({"s_x1"}, "inner")])
    failure = OperationalError("rollback to failed")
    # when
    run = run_scripted(
        exit_innermost(state, ValueError("block failed"), broken=False), {0: failure}
    )
    # then
    assert run.error is None
    assert (state.needs_rollback, state.rollback_exc) == (True, failure)
    assert hook_names(state) == ["inner"]


def test_exit_core_marks_and_swallows_a_failed_release_after_a_rollback_to():
    # given
    state = nested("s_x1", run_on_commit=[hook_entry({"s_x1"}, "inner")])
    failure = OperationalError("release failed")
    # when
    run = run_scripted(
        exit_innermost(state, ValueError("block failed"), broken=False), {1: failure}
    )
    # then
    assert run.error is None
    assert (state.needs_rollback, state.rollback_exc) == (True, failure)
    assert state.run_on_commit == []


def test_exit_core_of_a_marked_nested_block_without_exception_rolls_back_to_its_savepoint():
    # given
    cause = ValueError("inner failed")
    state = nested("s_x1", needs_rollback=True, rollback_exc=cause)
    # when
    run = run_scripted(exit_innermost(state, None, broken=False))
    # then
    assert run.requests == [_SavepointRollback("s_x1"), _SavepointRelease("s_x1")]
    assert run.result == ExitResult(outermost=False, marked_exit=True, cause=cause)
    assert (state.needs_rollback, state.rollback_exc) == (False, None)


# -- nested without a savepoint ----------------------------------------------------------------


def test_exit_core_of_a_nested_block_without_savepoint_marks_the_transaction_on_exception():
    # given
    state = nested(None)
    exc = ValueError("block failed")
    # when
    run = run_scripted(exit_innermost(state, exc, broken=False))
    # then
    assert run.requests == []
    assert (state.needs_rollback, state.rollback_exc) == (True, exc)
    assert run.result == ExitResult(outermost=False, marked_exit=False, cause=None)


def test_exit_core_of_a_nested_block_without_savepoint_does_nothing_on_a_normal_exit():
    # given
    state = nested(None)
    # when
    run = run_scripted(exit_innermost(state, None, broken=False))
    # then
    assert run.requests == []
    assert (state.needs_rollback, state.rollback_exc) == (False, None)
    assert run.result == ExitResult(outermost=False, marked_exit=False, cause=None)


def test_exit_core_of_a_marked_nested_block_without_savepoint_stays_marked():
    # given
    cause = ValueError("inner failed")
    state = nested(None, needs_rollback=True, rollback_exc=cause)
    # when
    run = run_scripted(exit_innermost(state, None, broken=False))
    # then
    assert run.requests == []
    assert (state.needs_rollback, state.rollback_exc) == (True, cause)
    assert run.result == ExitResult(outermost=False, marked_exit=True, cause=cause)


# -- exceptions the ported clauses do not handle (Decision 9) ----------------------------------


@pytest.mark.parametrize(
    ("exc", "index", "failure"),
    [
        pytest.param(None, 0, RuntimeError("not a database error"), id="release-runtime-error"),
        pytest.param(None, 0, ConcurrentQueryError("other task"), id="release-concurrent"),
        pytest.param(
            ValueError("block"), 0, ConcurrentQueryError("x"), id="rollback-to-concurrent"
        ),
        pytest.param(ValueError("block"), 1, RuntimeError("x"), id="release-after-rollback-to"),
    ],
)
def test_exit_core_marks_the_transaction_before_an_unhandled_nested_error_propagates(
    exc, index, failure
):
    # given
    state = nested("s_x1")
    # when
    run = run_scripted(exit_innermost(state, exc, broken=False), {index: failure})
    # then
    assert run.error is failure
    assert (state.needs_rollback, state.rollback_exc) == (True, failure)


# -- the stacks are popped whatever happened ---------------------------------------------------


@pytest.mark.parametrize(
    ("state", "exc", "failures", "expected"),
    [
        pytest.param(outermost(), None, {}, (0, 0), id="commit"),
        pytest.param(outermost(), None, {0: DatabaseError("x")}, (0, 0), id="failed-commit"),
        pytest.param(outermost(), ValueError("x"), {}, (0, 0), id="rollback"),
        pytest.param(nested("s_x1"), None, {}, (1, 0), id="release"),
        pytest.param(nested("s_x1"), None, {0: DatabaseError("x")}, (1, 0), id="failed-release"),
        pytest.param(nested("s_x1"), ValueError("x"), {0: Error("x")}, (1, 0), id="failed-rb-to"),
        pytest.param(nested("s_x1"), None, {0: RuntimeError("x")}, (1, 0), id="unhandled"),
        pytest.param(nested(None), ValueError("x"), {}, (1, 0), id="no-savepoint"),
    ],
)
def test_exit_core_pops_the_block_and_its_savepoint_in_every_case(state, exc, failures, expected):
    # when
    run_scripted(exit_innermost(state, exc, broken=False), failures)
    # then
    assert shape(state) == expected


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        pytest.param(outermost(), (0, 0), id="outermost"),
        pytest.param(nested("s_x1"), (1, 0), id="nested"),
    ],
)
def test_exit_core_of_a_broken_transaction_pops_the_block(state, expected):
    # when
    run_scripted(exit_innermost(state, None, broken=True))
    # then
    assert shape(state) == expected


# -- a block that is not the innermost open one (Decision 6, amended 2026-11-30) ---------------


def test_exit_core_of_a_broken_misordered_outermost_block_sends_no_rollback():
    # given: the outermost block leaves while a nested one is still open
    state = open_blocks(2)
    block = state.atomic_blocks[0]
    # when
    run = run_scripted(exit_core(state, block, None, broken=True))
    # then
    assert run.requests == []
    assert shape(state) == (0, 0)
    assert type(run.result.misordered) is RuntimeError
    assert run.result.outermost is True


def test_exit_core_of_a_misordered_outermost_block_rolls_back_and_clears_the_state():
    # given
    state = open_blocks(2)
    state.add_hook(named_hook("dropped"), robust=False)
    block = state.atomic_blocks[0]
    # when
    run = run_scripted(exit_core(state, block, None, broken=False))
    # then
    assert run.requests == [_Rollback()]
    assert (shape(state), hook_names(state), state.needs_rollback) == ((0, 0), [], False)
    assert str(run.result.misordered) == MISORDERED_EXIT_MESSAGE


def test_exit_core_swallows_a_failed_rollback_of_a_misordered_outermost_block():
    # given
    state = open_blocks(2)
    state.add_hook(named_hook("dropped"), robust=False)
    block = state.atomic_blocks[0]
    # when
    run = run_scripted(exit_core(state, block, None, broken=False), {0: OperationalError("x")})
    # then: the state is cleared all the same
    assert (run.requests, run.error) == ([_Rollback()], None)
    assert (shape(state), hook_names(state), state.needs_rollback) == ((0, 0), [], False)
    assert type(run.result.misordered) is RuntimeError


@pytest.mark.parametrize(
    ("position", "sids"),
    [
        pytest.param(1, [None, None], id="first-nested"),
        pytest.param(2, ["s_x1", None], id="second-nested"),
    ],
)
def test_exit_core_of_a_misordered_nested_block_takes_the_savepoints_above_it_away(position, sids):
    # given: four open blocks (savepoints s_x1..s_x3); the one at `position` leaves early
    state = open_blocks(4)
    block = state.atomic_blocks[position]
    # when
    run = run_scripted(exit_core(state, block, None, broken=False))
    # then: no request; its own savepoint is gone and the ones above it are None
    assert run.requests == []
    assert block not in state.atomic_blocks
    assert (shape(state), state.savepoint_ids) == ((3, 2), sids)


def test_exit_core_of_a_misordered_nested_block_marks_the_transaction_with_the_order_error():
    # given
    state = open_blocks(3)
    block = state.atomic_blocks[1]
    # when
    run = run_scripted(exit_core(state, block, None, broken=False))
    # then
    assert state.needs_rollback is True
    assert state.rollback_exc is run.result.misordered
    assert str(run.result.misordered) == MISORDERED_EXIT_MESSAGE
    assert run.result.outermost is False


@pytest.mark.parametrize(
    "count",
    [
        pytest.param(0, id="transaction-ended"),
        pytest.param(2, id="another-transaction-open"),
    ],
)
def test_exit_core_of_a_block_no_longer_open_sends_nothing_and_reports_the_order_error(count):
    # given: `count` open blocks, none of them the one that leaves
    state = open_blocks(count)
    before = shape(state)
    # when
    run = run_scripted(exit_core(state, Block(), None, broken=False))
    # then
    assert run.requests == []
    assert shape(state) == before
    assert type(run.result.misordered) is RuntimeError
    assert (run.result.outermost, run.result.marked_exit) == (False, False)

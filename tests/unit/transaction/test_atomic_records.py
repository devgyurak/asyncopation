"""One `AsyncAtomic` instance shared by tasks and re-entered in one task: its open blocks are
recorded per task (ADR-0011 Decision 5)."""

import pytest
from django.db.transaction import TransactionManagementError

from asyncopation import ConcurrentQueryError
from asyncopation.connection.executor import _SUSPENDED_HOLDER_MESSAGE
from asyncopation.transaction.core import MISORDERED_EXIT_MESSAGE
from tests.support.transaction.unit_atomic import (
    ambiguous_exit_in_another_task,
    exit_in_another_task,
    exit_with_an_exception_in_another_task,
    gathered_shared_instance,
    kinds,
    notes_of,
    shared_instance_nested_in_one_task,
)
from tests.support.transaction.unit_records import (
    generator_with_an_exit_stack_consumed_inside_a_shared_block,
    other_scopes_block_left_inside_a_generator,
    outer_generator_left_unmatched_over_a_broken_inner_one,
    own_generator_closed_inside_a_later_block,
    shared_block_left_unmatched_around_a_broken_async_for,
    shared_instance_entered_by_a_helper_left_directly,
    shared_instance_entered_through_an_exit_stack,
    shared_instance_nested_in_one_frame,
    unmatched_exit_above_a_helper_entered_block,
    unmatched_exit_beside_only_suspended_generator_records,
)


async def test_one_instance_shared_by_concurrent_tasks_opens_one_transaction_each(execenv):
    # when
    concurrent = await gathered_shared_instance(execenv, 3)
    # then
    assert concurrent.errors == []
    assert concurrent.borrows == 3
    assert concurrent.kinds == {"begin": 3, "fetch_all": 3, "commit": 3}


async def test_one_instance_nested_twice_in_one_task_nests_a_savepoint(execenv):
    # when
    await shared_instance_nested_in_one_task()
    # then
    assert kinds(execenv) == ["begin", "savepoint", "release_savepoint", "commit"]


async def test_an_exit_in_a_task_without_a_record_uses_the_only_open_record(execenv):
    # when
    foreign = await exit_in_another_task(execenv)
    # then: the record was used, so the COMMIT reached the owner check of its executor
    assert type(foreign.error) is ConcurrentQueryError


async def test_an_exit_in_a_task_without_a_record_releases_the_pin(execenv):
    # when
    foreign = await exit_in_another_task(execenv)
    # then: the refused COMMIT left the transaction to the driver's reset on return
    assert (foreign.in_flight, foreign.released, foreign.kinds) == (
        0,
        [True],
        ["begin", "rollback"],
    )


async def test_a_refused_exit_request_is_a_note_on_the_exception_of_the_block(execenv):
    # when
    returned, block_error = await exit_with_an_exception_in_another_task(execenv)
    # then: the block's exception is not suppressed (`__aexit__` returned None) and carries
    # the refusal
    assert returned is None
    assert len(notes_of(block_error)) == 1
    assert "ConcurrentQueryError" in notes_of(block_error)[0]


async def test_an_exit_with_several_open_records_and_none_of_its_task_raises_runtime_error(
    execenv,
):
    # when
    error, _kinds = await ambiguous_exit_in_another_task(execenv)
    # then
    assert type(error) is RuntimeError
    assert "contextlib.aclosing" in str(error)


async def test_a_refused_ambiguous_exit_touches_no_record(execenv):
    # when
    _error, logged_kinds = await ambiguous_exit_in_another_task(execenv)
    # then: the owner exits both of its blocks normally afterwards
    assert logged_kinds == ["begin", "savepoint", "release_savepoint", "commit"]


async def test_one_instance_nested_twice_in_one_frame_exits_the_inner_block_first(execenv):
    # when
    logged = await shared_instance_nested_in_one_frame(execenv)
    # then: the savepoint is released before the outer block's next write; then COMMIT
    assert logged == [
        ("begin", None),
        ("execute", "INSERT outer"),
        ("savepoint", "s_x1"),
        ("execute", "INSERT inner"),
        ("release_savepoint", "s_x1"),
        ("execute", "INSERT after"),
        ("commit", None),
    ]


async def test_one_instance_entered_through_an_exit_stack_exits_in_reverse_order(execenv):
    # when: entered from enter_async_context, left from AsyncExitStack.__aexit__
    error, logged = await shared_instance_entered_through_an_exit_stack(execenv)
    # then
    assert error is None
    assert logged == [
        ("begin", None),
        ("execute", "INSERT outer"),
        ("savepoint", "s_x1"),
        ("execute", "INSERT inner"),
        ("release_savepoint", "s_x1"),
        ("commit", None),
    ]


async def test_an_inner_block_entered_by_a_helper_and_left_directly_exits_in_reverse_order(
    execenv,
):
    # when: `await begin()` runs S.__aenter__() in a helper coroutine; the caller runs S.__aexit__()
    error, logged, in_flight = await shared_instance_entered_by_a_helper_left_directly(execenv)
    # then: the inner savepoint is released, the outer block keeps writing and commits
    assert error is None
    assert logged == [
        ("begin", None),
        ("execute", "INSERT outer"),
        ("savepoint", "s_x1"),
        ("execute", "INSERT inner"),
        ("release_savepoint", "s_x1"),
        ("execute", "INSERT after"),
        ("commit", None),
    ]
    assert in_flight == 0


@pytest.mark.parametrize("generator_entry", ["direct", "exit_stack", "helper"])
@pytest.mark.parametrize("how", ["exit_stack", "helper"])
async def test_a_block_left_without_a_frame_match_skips_a_suspended_generators_record(
    execenv, how, generator_entry
):
    # when: the exit matches no record, and the task's last record is the generator's
    left = await shared_block_left_unmatched_around_a_broken_async_for(
        execenv, how, generator_entry
    )
    # then: the outer block is left out of nesting order - rolled back, RuntimeError
    assert type(left.error) is RuntimeError
    assert str(left.error) == MISORDERED_EXIT_MESSAGE
    assert left.logged == [
        ("begin", None),
        ("commit", None),  # the earlier block that made the instance shared
        ("begin", None),
        ("execute", "INSERT w1"),
        ("savepoint", "s_x1"),
        ("rollback", None),
    ]


@pytest.mark.parametrize("generator_entry", ["direct", "exit_stack", "helper"])
@pytest.mark.parametrize("how", ["exit_stack", "helper"])
async def test_the_generator_closed_after_an_unmatched_exit_sends_nothing(
    execenv, how, generator_entry
):
    # when
    left = await shared_block_left_unmatched_around_a_broken_async_for(
        execenv, how, generator_entry
    )
    # then: its block's transaction already ended with the outer block
    assert left.close_error is None
    assert left.logged_after_close == left.logged


@pytest.mark.parametrize("generator_entry", ["direct", "exit_stack", "helper"])
@pytest.mark.parametrize("how", ["exit_stack", "helper"])
async def test_the_pin_returns_once_the_generator_after_an_unmatched_exit_is_closed(
    execenv, how, generator_entry
):
    # when
    left = await shared_block_left_unmatched_around_a_broken_async_for(
        execenv, how, generator_entry
    )
    # then
    assert left.in_flight == 0


async def test_an_unmatched_exit_beside_only_suspended_generator_records_leaves_the_last_one(
    execenv,
):
    # when: the task's only records were entered by two suspended generators (the inner one
    # nested in the outer one); a helper runs S.__aexit__
    left = await unmatched_exit_beside_only_suspended_generator_records(execenv)
    # then: the fallback leaves the last record (the inner generator's savepoint): its release is
    # refused by the suspended holder and nothing is sent - had the first (outer) record been
    # left, its ROLLBACK would be logged here
    assert type(left.error) is ConcurrentQueryError
    assert str(left.error) == _SUSPENDED_HOLDER_MESSAGE
    assert left.logged == [
        ("begin", None),
        ("commit", None),  # the earlier block that made the instance shared
        ("begin", None),
        ("execute", "INSERT g1"),
        ("savepoint", "s_x1"),
        ("execute", "INSERT g2"),
    ]


async def test_closing_a_generator_whose_record_an_unmatched_exit_left_is_refused_and_sends_nothing(
    execenv,
):
    # when
    left = await unmatched_exit_beside_only_suspended_generator_records(execenv)
    # then: no record of the inner generator is left for its own exit (the shared refusal)
    assert type(left.close_error) is RuntimeError
    assert "contextlib.aclosing" in str(left.close_error)
    assert left.logged_after_close == left.logged


async def test_the_outer_generator_beside_a_record_an_unmatched_exit_left_still_leaves_its_own(
    execenv,
):
    # when
    left = await unmatched_exit_beside_only_suspended_generator_records(execenv)
    # then: the outer generator's record was kept for its own exit, which rolls the transaction
    # back (its nested block was refused); the pin is returned
    assert left.outer_close_error is None
    assert left.logged_after_outer_close == [*left.logged, ("rollback", None)]
    assert left.in_flight == 0


async def test_an_unmatched_exit_leaves_the_last_record_outside_a_suspended_generator(execenv):
    # when: records [outer (frame-matched), inner (helper-entered), suspended generator's]; a helper
    # runs S.__aexit__
    left = await unmatched_exit_above_a_helper_entered_block(execenv)
    # then: the inner block is left out of nesting order (a nested one: marked, nothing sent); had
    # the outer one been left, its ROLLBACK would be logged here
    assert type(left.inner_error) is RuntimeError
    assert str(left.inner_error) == MISORDERED_EXIT_MESSAGE
    assert left.logged_after_inner == [
        ("begin", None),
        ("execute", "INSERT outer"),
        ("savepoint", "s_x1"),
        ("execute", "INSERT inner"),
        ("savepoint", "s_x2"),
    ]


async def test_the_outer_block_after_an_unmatched_inner_exit_rolls_back_once(execenv):
    # when
    left = await unmatched_exit_above_a_helper_entered_block(execenv)
    # then: the outer block, still open, is left by its own frame out of nesting order; the
    # generator's block closes afterwards without a request; the pin is returned
    assert type(left.outer_error) is RuntimeError
    assert str(left.outer_error) == MISORDERED_EXIT_MESSAGE
    assert left.logged == [*left.logged_after_inner, ("rollback", None)]
    assert left.close_error is None
    assert left.logged_after_close == left.logged
    assert left.in_flight == 0


async def test_a_generator_entering_through_an_exit_stack_consumed_inside_the_block_commits(
    execenv,
):
    # when: the generator's own exit (from AsyncExitStack.__aexit__) runs while it is running
    error, logged, in_flight = await generator_with_an_exit_stack_consumed_inside_a_shared_block(
        execenv
    )
    # then: a plain nested block
    assert error is None
    assert logged == [
        ("begin", None),
        ("execute", "INSERT outer"),
        ("savepoint", "s_x1"),
        ("execute", "INSERT row"),
        ("execute", "INSERT row"),
        ("release_savepoint", "s_x1"),
        ("commit", None),
    ]
    assert in_flight == 0


@pytest.mark.parametrize("how", ["exit_stack", "helper"])
async def test_an_outer_generators_unmatched_exit_over_a_broken_inner_one_leaves_out_of_order(
    execenv, how
):
    # when: the outer generator broke out of an inner one entering S through an AsyncExitStack;
    # the outer one's own exit matches no frame
    left = await outer_generator_left_unmatched_over_a_broken_inner_one(execenv, how)
    # then: the inner record is held by the suspended inner generator (the innermost one), so the
    # exit leaves the outer record out of nesting order - not the inner savepoint
    assert type(left.error) is RuntimeError
    assert str(left.error) == MISORDERED_EXIT_MESSAGE
    assert left.logged == [
        ("begin", None),
        ("execute", "INSERT outer"),
        ("savepoint", "s_x1"),
        ("rollback", None),
    ]


@pytest.mark.parametrize("how", ["exit_stack", "helper"])
async def test_the_inner_generator_closed_after_its_outer_ones_unmatched_exit_sends_nothing(
    execenv, how
):
    # when
    left = await outer_generator_left_unmatched_over_a_broken_inner_one(execenv, how)
    # then: its savepoint went with the outer block's rollback; the pin is returned
    assert left.close_error is None
    assert left.logged_after_close == left.logged
    assert left.in_flight == 0


@pytest.mark.parametrize("entry", ["direct", "exit_stack", "helper"])
async def test_closing_the_tasks_own_generator_inside_a_later_block_marks_the_transaction(
    execenv, entry
):
    # when: the generator's exit (from the generator, through an exit stack or a helper) matches
    # no record by its frame
    closed = await own_generator_closed_inside_a_later_block(execenv, entry)
    # then: the generator's record is left out of nesting order - the transaction is marked, the
    # later block's write is refused and nothing commits
    assert closed.close_error is None
    assert type(closed.after_close) is TransactionManagementError
    assert type(closed.error) is TransactionManagementError
    assert closed.logged == [
        ("begin", None),
        ("savepoint", "s_x1"),
        ("execute", "INSERT gen"),
        ("savepoint", "s_x2"),
        ("execute", "INSERT before-close"),
        ("rollback", None),
    ]
    assert closed.in_flight == 0


async def test_another_scopes_block_left_inside_a_generator_fails_loudly(execenv):
    # when: the documented limit - the exit leaves the generator's record, not the task's block
    left = await other_scopes_block_left_inside_a_generator(execenv)
    # then: out of nesting order - RuntimeError, the transaction rolled back, nothing commits
    assert type(left.close_error) is RuntimeError
    assert str(left.close_error) == MISORDERED_EXIT_MESSAGE
    assert type(left.error) is TransactionManagementError
    assert left.logged == [
        ("begin", None),
        ("savepoint", "s_x1"),
        ("execute", "INSERT gen"),
        ("savepoint", "s_x2"),
        ("execute", "INSERT task"),
        ("rollback", None),
    ]
    assert left.in_flight == 0

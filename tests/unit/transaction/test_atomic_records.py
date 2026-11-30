"""One `AsyncAtomic` instance shared by tasks and re-entered in one task: its open blocks are
recorded per task (ADR-0011 Decision 5)."""

import pytest

from asyncopation import ConcurrentQueryError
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
    shared_block_left_unmatched_around_a_broken_async_for,
    shared_instance_entered_by_a_helper_left_directly,
    shared_instance_entered_through_an_exit_stack,
    shared_instance_nested_in_one_frame,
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


@pytest.mark.parametrize("generator_entry", ["direct", "exit_stack"])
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


@pytest.mark.parametrize("generator_entry", ["direct", "exit_stack"])
@pytest.mark.parametrize("how", ["exit_stack", "helper"])
async def test_the_generator_closed_after_an_unmatched_exit_sends_nothing_and_the_pin_returns(
    execenv, how, generator_entry
):
    # when
    left = await shared_block_left_unmatched_around_a_broken_async_for(
        execenv, how, generator_entry
    )
    # then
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

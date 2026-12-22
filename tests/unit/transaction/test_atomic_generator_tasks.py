"""A block opened inside an async generator belongs to the task that ran that step (#98, ADR-0001
Decision 3): when another task resumes the generator inside the block, the body's statements are
refused; they never run on another connection, silently outside the transaction."""

import pytest

from asyncopation import ConcurrentQueryError
from tests.support.transaction.unit_generator_tasks import (
    ABANDONED,
    OPENERS,
    USES,
    exit_part_of_a_context_manager_in_another_task,
    fixture_teardown_after_its_setup_task_is_gone,
    generator_ended_inside_a_block_of_its_shared_instance,
    outer_block_after_a_foreign_inner_step,
    pins_a_shared_instance_keeps,
    rows_of_a_generator_freed_without_its_exit,
    second_step_in_another_task,
    second_step_inside_the_drivers_own_block,
    second_step_of,
    second_step_with_a_stale_row,
    statement_elsewhere,
    step_after_the_owner_task_is_gone,
)


@pytest.mark.parametrize("opener", sorted(OPENERS))
@pytest.mark.parametrize("what", sorted(USES))
async def test_a_step_run_by_another_task_is_refused_inside_the_block(execenv, what, opener):
    # when
    step = await second_step_in_another_task(execenv, what, opener)
    # then: nothing was borrowed and nothing sent
    assert type(step.error) is ConcurrentQueryError
    assert (step.borrows, step.sent) == (0, [])
    assert step.in_flight == 0


@pytest.mark.parametrize(
    "shape",
    [
        "nested block",
        "a block after a nested one",
        "block in a context manager",
        "block in an inner generator",
    ],
)
async def test_a_foreign_step_is_refused_however_the_generator_holds_the_block(execenv, shape):
    # when
    step = await second_step_of(execenv, shape)
    # then
    assert type(step.error) is ConcurrentQueryError
    assert (step.borrows, step.sent, step.in_flight) == (0, [], 0)


@pytest.mark.parametrize("rounds", [0, 1, 2, 3, 20])
@pytest.mark.parametrize("opener", ABANDONED)
async def test_a_step_is_refused_once_the_task_that_opened_the_block_is_gone(
    execenv, opener, rounds
):
    # when: the loop may roll the transaction back before the second step
    step = await step_after_the_owner_task_is_gone(execenv, opener, rounds)
    # then: the statement never runs outside the transaction it was written in
    assert type(step.error) is ConcurrentQueryError
    assert "another task opened in an earlier step" in str(step.error)
    assert "execute" not in step.sent
    # and the generator is on its own again after the block
    assert step.after_block is None
    assert (step.rows, step.in_flight) == (0, 0)


@pytest.mark.parametrize("ends", ["in its task", "once its task is gone"])
async def test_a_shared_instance_keeps_the_pins_of_suspended_generators_only(execenv, ends):
    # when
    before, after = await pins_a_shared_instance_keeps(execenv, ends)
    # then: the two blocks of the first generator are gone, the second one's is kept
    assert before == ["two", "two", "one"]
    assert after == ["one"]


@pytest.mark.parametrize("owner", ["alive", "gone"])
async def test_a_generator_ended_by_another_task_never_leaves_that_task_s_block(execenv, owner):
    # when
    ended = await generator_ended_inside_a_block_of_its_shared_instance(execenv, owner)
    # then: the exit is refused, and the task's own block goes on and commits
    assert type(ended.refused) is RuntimeError
    assert ended.sent == ["execute", "commit"]
    assert ended.own_borrows == 0
    assert (ended.rows, ended.kept, ended.in_flight) == (0, [], 0)


async def test_an_inner_foreign_exit_leaves_the_outer_generator_in_its_block(execenv):
    # when
    step = await outer_block_after_a_foreign_inner_step(execenv)
    # then
    assert type(step.error) is ConcurrentQueryError
    assert (step.borrows, step.sent, step.in_flight) == (0, [], 0)


async def test_a_teardown_is_refused_once_the_setup_task_is_gone(execenv):
    # when
    step = await fixture_teardown_after_its_setup_task_is_gone(execenv)
    # then
    assert type(step.error) is ConcurrentQueryError
    assert (step.borrows, step.sent, step.in_flight) == (0, [], 0)


def test_a_generator_freed_without_its_exit_leaves_no_row(sync_execenv):
    # when
    inside, afterwards = rows_of_a_generator_freed_without_its_exit(sync_execenv)
    # then
    assert (inside, afterwards) == (1, 0)


@pytest.mark.parametrize("left_by", ["another function", "the same function"])
async def test_a_row_left_under_a_reused_frame_id_is_ignored_and_replaced(execenv, left_by):
    # when
    before_the_block, step = await second_step_with_a_stale_row(execenv, left_by)
    # then
    assert before_the_block is None
    assert type(step.error) is ConcurrentQueryError
    assert (step.borrows, step.sent, step.in_flight) == (0, [], 0)


async def test_a_step_run_inside_another_task_s_own_block_does_not_join_it(execenv):
    # when
    step = await second_step_inside_the_drivers_own_block(execenv)
    # then
    assert type(step.error) is ConcurrentQueryError
    assert (step.borrows, step.sent, step.in_flight) == (0, [], 0)


async def test_the_exit_part_of_a_context_manager_run_by_another_task_is_refused(execenv):
    # when
    step = await exit_part_of_a_context_manager_in_another_task(execenv)
    # then
    assert type(step.error) is ConcurrentQueryError
    assert (step.borrows, step.sent, step.in_flight) == (0, [], 0)


@pytest.mark.parametrize(
    ("where", "borrows"),
    [
        ("another task", 1),
        ("another alias", 1),
        ("the owner's step", 0),
        ("after the block", 1),
    ],
)
async def test_a_statement_outside_the_foreign_step_runs(execenv, where, borrows):
    # when
    unaffected = await statement_elsewhere(execenv, where)
    # then
    assert unaffected.errors == [None]
    assert unaffected.borrows == borrows
    assert unaffected.left == 0

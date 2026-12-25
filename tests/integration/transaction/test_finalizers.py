"""Blocks exited in another task, blocks exited out of nesting order, a block held by a suspended
generator and blocks open during `close()` (ADR-0011 Decisions 5, 6 and 9, amended 2026-11-30;
ADR-0001 Decisions 3 amendment and 10a). The
finalizer scenarios run on a pool of one connection, so "the next borrower" gets the connection the
block held."""

import pytest
from django.db.transaction import TransactionManagementError

from asyncopation import ConcurrentQueryError
from asyncopation.connection.executor import _SUSPENDED_HOLDER_MESSAGE
from asyncopation.transaction.core import MISORDERED_EXIT_MESSAGE
from tests.support.hooks.aborts import notes_of
from tests.support.transaction.live_finalizers import (
    SHARED_CASES,
    block_in_an_async_context_manager,
    close_while_block_open,
    eager_task_inside_a_generator,
    entered_once_owner_done,
    generator_exhausted_in_another_task,
    generator_finalized_in_another_task,
    generator_with_an_exit_stack_consumed_inside_a_shared_block,
    inner_block_entered_by_a_helper_left_directly,
    loop_body_inside_an_enclosing_block,
    nested_generator_finalized_in_another_task,
    outer_block_around_a_broken_off_generator,
    outer_block_left_while_a_generator_block_is_open,
    outer_generator_over_a_suspended_inner_holder,
    own_generator_closed_inside_a_later_block,
    second_step_run_by_another_task,
    shared_block_around_its_own_generator,
    shared_block_left_unmatched_around_a_broken_async_for,
    shared_holder_closed_by_a_task_without_a_block,
    shared_holder_closed_in_a_block_after_its_owner_ended,
    shared_holder_closed_inside_another_block,
    shared_instance_finalized_elsewhere,
    statement_after_the_holder_was_closed,
    statements_between_yields,
    write_beside_a_suspended_holder,
)
from tests.support.transaction.live_sql import OverlappingBlocks, overlapping_blocks

HOW = pytest.mark.parametrize("how", ["aclose", "athrow"])
# How a generator enters S: "exit_stack" / "helper" (AsyncExitStack.enter_async_context or a
# helper coroutine running S.__aenter__()) leave no exit frame matching its record.
GENERATOR_ENTRY = pytest.mark.parametrize("generator_entry", ["direct", "exit_stack", "helper"])


# --------------------------------------------------------------------------- the fixture
async def test_the_single_pool_fixture_hands_the_next_borrower_the_same_connection(single_pool):
    # when: a second block starts while the first holds its connection
    outcome = await overlapping_blocks()
    # then: it waits for that connection instead of opening another
    assert outcome == OverlappingBlocks(second_waited=True, same_connection=True)


# --------------------------------------------------------------------------- finalized elsewhere
@HOW
async def test_a_block_finalized_in_another_task_does_not_commit(single_pool, how):
    # when
    outcome = await generator_finalized_in_another_task(single_pool, how=how)
    # then
    assert "COMMIT" not in outcome.controls
    assert outcome.rows == []


@HOW
async def test_a_block_finalized_in_another_task_runs_no_hook(single_pool, how):
    # when
    outcome = await generator_finalized_in_another_task(single_pool, how=how)
    # then
    assert outcome.ran == []


async def test_aclose_in_another_task_completes_without_an_error(single_pool):
    # when
    outcome = await generator_finalized_in_another_task(single_pool, how="aclose")
    # then
    assert outcome.error is None


async def test_athrow_in_another_task_keeps_the_original_exception(single_pool):
    # when
    outcome = await generator_finalized_in_another_task(single_pool, how="athrow")
    # then
    assert outcome.error is outcome.thrown


async def test_the_refused_exit_is_a_note_on_the_original_exception(single_pool):
    # when
    outcome = await generator_finalized_in_another_task(single_pool, how="athrow")
    # then
    assert "ConcurrentQueryError" in " ".join(notes_of(outcome.error))


@HOW
async def test_the_next_borrower_is_in_autocommit_and_does_not_see_the_write(single_pool, how):
    # when
    outcome = await generator_finalized_in_another_task(single_pool, how=how)
    # then
    assert (outcome.next_in_transaction, outcome.next_sees) == (False, [])


@HOW
async def test_a_block_finalized_in_another_task_returns_the_pool_to_its_baseline(single_pool, how):
    # when
    outcome = await generator_finalized_in_another_task(single_pool, how=how)
    # then
    assert outcome.pool_after == outcome.pool_before


async def test_a_commit_refused_in_another_task_raises_concurrent_query_error(single_pool):
    # when
    outcome = await generator_exhausted_in_another_task(single_pool)
    # then
    assert isinstance(outcome.error, ConcurrentQueryError)
    assert outcome.ran == []


async def test_a_commit_refused_in_another_task_leaves_no_open_transaction(single_pool):
    # when
    outcome = await generator_exhausted_in_another_task(single_pool)
    # then
    assert (outcome.next_in_transaction, outcome.next_sees, outcome.rows) == (False, [], [])
    assert outcome.pool_after == outcome.pool_before


async def test_a_nested_block_finalized_in_another_task_marks_the_outer_block(single_pool):
    # when
    outcome = await nested_generator_finalized_in_another_task(single_pool)
    # then
    assert isinstance(outcome.outer_error, TransactionManagementError)


async def test_the_outer_block_of_a_nested_block_finalized_elsewhere_cannot_commit(single_pool):
    # when
    outcome = await nested_generator_finalized_in_another_task(single_pool)
    # then
    assert outcome.controls[:2] == ["BEGIN", "SAVEPOINT sp1"]  # both blocks were open
    assert "COMMIT" not in outcome.controls
    assert outcome.rows == []
    assert outcome.pool_after == outcome.pool_before


# --------------------------------------------------------------------------- shared instance
@pytest.mark.parametrize("case", SHARED_CASES)
async def test_a_shared_instance_refuses_an_exit_from_another_task_naming_aclosing(table, case):
    # when
    outcome = await shared_instance_finalized_elsewhere(table, case=case)
    # then
    assert outcome.owner_error is None  # the owner opened its blocks
    assert isinstance(outcome.error, RuntimeError)
    assert "aclosing" in str(outcome.error)


@pytest.mark.parametrize(
    ("case", "in_flight"),
    [
        pytest.param("two-open-records", 1, id="two-open-records"),
        pytest.param("one-open-record", 1, id="one-open-record"),
        pytest.param("rollback-exc-holds-owner", 1, id="rollback-exc-holds-owner"),
        pytest.param("other-task", 2, id="other-task"),
    ],
)
async def test_a_refused_shared_exit_keeps_the_owner_pin_until_the_owner_is_collected(
    table, case, in_flight
):
    # when
    outcome = await shared_instance_finalized_elsewhere(table, case=case)
    # then
    assert outcome.in_flight_while_owner_alive == in_flight
    assert outcome.owner_collected is True
    assert outcome.pool_after_collection.in_flight == 0


@pytest.mark.parametrize(
    "case", ["two-open-records", "one-open-record", "rollback-exc-holds-owner"]
)
async def test_a_refused_shared_exit_returns_the_pool_to_its_baseline_once_collected(table, case):
    # when
    outcome = await shared_instance_finalized_elsewhere(table, case=case)
    # then
    assert outcome.pool_after_collection == outcome.pool_before


async def test_a_refused_shared_exit_beside_another_task_leaves_no_connection_in_use(table):
    # when
    outcome = await shared_instance_finalized_elsewhere(table, case="other-task")
    # then: the second connection stays idle in the pool, so only the busy counters are compared
    after = outcome.pool_after_collection
    assert (after.in_use, after.waiting, after.in_flight) == (0, 0, 0)


@pytest.mark.parametrize(
    ("case", "rows"),
    [
        pytest.param("two-open-records", [], id="two-open-records"),
        pytest.param("one-open-record", [], id="one-open-record"),
        pytest.param("rollback-exc-holds-owner", [], id="rollback-exc-holds-owner"),
        pytest.param("other-task", ["c"], id="other-task"),
    ],
)
async def test_a_refused_shared_exit_touches_no_record(table, case, rows):
    # when
    outcome = await shared_instance_finalized_elsewhere(table, case=case)
    # then: only the other task's block, whose record was left alone, commits
    assert outcome.other_error is None
    assert outcome.rows == rows


@GENERATOR_ENTRY
async def test_closing_a_shared_generator_inside_another_tasks_block_raises_runtime_error(
    table, generator_entry
):
    # when: task B, inside its own `async with S:`, closes task A's generator that holds S
    outcome = await shared_holder_closed_inside_another_block(table, generator_entry)
    # then: the shared-instance refusal, naming contextlib.aclosing
    assert type(outcome.close_error) is RuntimeError
    assert "contextlib.aclosing" in str(outcome.close_error)


@GENERATOR_ENTRY
async def test_after_a_refused_close_the_closing_task_keeps_writing_in_its_own_transaction(
    table, generator_entry
):
    # when
    outcome = await shared_holder_closed_inside_another_block(table, generator_entry)
    # then: same session, still inside a transaction (no borrowed autocommit connection)
    assert outcome.statement_error is None
    assert (outcome.in_transaction_after, outcome.same_session) == (True, True)


@GENERATOR_ENTRY
async def test_the_block_of_a_task_that_refused_a_close_commits_only_its_own_writes(
    table, generator_entry
):
    # when
    outcome = await shared_holder_closed_inside_another_block(table, generator_entry)
    # then: A's BEGIN, B's BEGIN and COMMIT; A's "a" stays uncommitted
    assert (outcome.block_error, outcome.owner_error) == (None, None)
    assert outcome.controls == ["BEGIN", "BEGIN", "COMMIT"]
    assert outcome.rows == ["b1", "b2"]


async def test_closing_a_shared_generator_whose_owner_ended_inside_a_block_raises_runtime_error(
    table,
):
    # when: A's generator holds S and A is gone; task B closes it inside its own `async with S:`
    outcome = await shared_holder_closed_in_a_block_after_its_owner_ended(table)
    # then: the generator's exit does not fall back to B's block; the shared-instance refusal
    assert (outcome.owner_error, outcome.owner_collected) == (None, True)
    assert type(outcome.close_error) is RuntimeError
    assert "contextlib.aclosing" in str(outcome.close_error)


async def test_the_block_closing_a_generator_whose_owner_ended_commits_both_its_writes(table):
    # when
    outcome = await shared_holder_closed_in_a_block_after_its_owner_ended(table)
    # then: b2 ran in B's own transaction on B's session; B commits b1 and b2, A's "a" is gone
    assert (outcome.statement_error, outcome.block_error) == (None, None)
    assert (outcome.in_transaction_after, outcome.same_session) == (True, True)
    assert outcome.controls == ["BEGIN", "COMMIT"]
    assert outcome.rows == ["b1", "b2"]
    assert outcome.pool_after == outcome.pool_before


@GENERATOR_ENTRY
async def test_the_owner_pin_of_a_generator_refused_elsewhere_is_returned_once_the_owner_is_gone(
    table, generator_entry
):
    # when
    outcome = await shared_holder_closed_inside_another_block(table, generator_entry)
    # then: held while A lives; returned (A's write rolled back) once A is collected. B's
    # connection stays idle in the pool, so only the busy counters are compared
    after = outcome.pool_after_collection
    assert outcome.in_flight_while_owner_alive == 1
    assert outcome.owner_collected is True
    assert (after.in_use, after.waiting, after.in_flight) == (0, 0, 0)
    assert outcome.rows_after_collection == ["b1", "b2"]


# --------------------------------------------------------------------------- closed by a blockless task
@GENERATOR_ENTRY
async def test_a_task_without_a_block_closing_a_shared_generator_raises_runtime_error(
    table, generator_entry
):
    # when: task B, holding no block of S, closes task A's generator that holds S
    outcome = await shared_holder_closed_by_a_task_without_a_block(table, generator_entry)
    # then: the shared-instance refusal, naming contextlib.aclosing
    assert type(outcome.close_error) is RuntimeError
    assert "contextlib.aclosing" in str(outcome.close_error)


@GENERATOR_ENTRY
async def test_the_owner_of_a_generator_a_blockless_task_closed_cannot_write_or_commit(
    table, generator_entry
):
    # when
    outcome = await shared_holder_closed_by_a_task_without_a_block(table, generator_entry)
    # then: A's pin is held by the closed generator: its next write is refused, nothing commits
    assert type(outcome.use_error) is ConcurrentQueryError
    assert outcome.owner_error is None
    assert outcome.controls == ["BEGIN"]
    assert outcome.rows == []


@GENERATOR_ENTRY
async def test_the_pool_returns_to_its_baseline_once_the_owner_of_a_generator_closed_elsewhere_is_done(
    table, generator_entry
):
    # when
    outcome = await shared_holder_closed_by_a_task_without_a_block(table, generator_entry)
    # then: held while A lives; returned (A's write rolled back) once A is done and collected
    assert outcome.in_flight_while_owner_alive == 1
    assert outcome.owner_collected is True
    assert outcome.pool_after_collection == outcome.pool_before


# --------------------------------------------------------------------------- entered once, owner done
ROLLBACK_EXC = pytest.mark.parametrize(
    "via_rollback_exc", [False, True], ids=["held-by-the-test", "held-through-rollback-exc"]
)


@ROLLBACK_EXC
async def test_an_instance_entered_once_is_left_by_a_finalizer_after_its_owner_is_done(
    single_pool, via_rollback_exc
):
    # when
    outcome = await entered_once_owner_done(single_pool, via_rollback_exc=via_rollback_exc)
    # then
    assert (outcome.owner_error, outcome.owner_done) == (None, True)
    assert outcome.error is outcome.thrown


@ROLLBACK_EXC
async def test_the_finalizer_attempts_the_rollback_and_notes_its_refusal(
    single_pool, via_rollback_exc
):
    # when
    outcome = await entered_once_owner_done(single_pool, via_rollback_exc=via_rollback_exc)
    # then: the one request asked of the executor was the ROLLBACK, refused by the owner rule
    # (before any event, so no observer saw it); the refusal is the note
    assert outcome.attempts == [("rollback", "ConcurrentQueryError")]
    assert "ConcurrentQueryError" in " ".join(notes_of(outcome.error))
    assert "COMMIT" not in outcome.controls
    assert outcome.rows == []


@ROLLBACK_EXC
async def test_the_finalizer_of_a_done_owner_returns_the_pool_to_its_baseline(
    single_pool, via_rollback_exc
):
    # when
    outcome = await entered_once_owner_done(single_pool, via_rollback_exc=via_rollback_exc)
    # then
    assert outcome.error is outcome.thrown  # the finalizer left the block
    assert outcome.pool_after == outcome.pool_before


# --------------------------------------------------------------------------- nesting order
async def test_an_outer_block_left_before_a_generator_block_raises_runtime_error(single_pool):
    # when
    outcome = await outer_block_around_a_broken_off_generator(single_pool)
    # then
    assert isinstance(outcome.error, RuntimeError)
    assert "aclosing" in str(outcome.error)


async def test_an_outer_block_left_before_a_generator_block_rolls_back(single_pool):
    # when
    outcome = await outer_block_around_a_broken_off_generator(single_pool)
    # then
    assert outcome.controls[:2] == ["BEGIN", "SAVEPOINT sp1"]  # both blocks were open
    assert "ROLLBACK" in outcome.controls
    assert "COMMIT" not in outcome.controls
    assert (outcome.rows, outcome.ran) == ([], [])


async def test_an_outer_block_left_before_a_generator_block_returns_its_pin(single_pool):
    # when
    outcome = await outer_block_around_a_broken_off_generator(single_pool)
    # then
    assert isinstance(outcome.error, RuntimeError)  # the scenario reached the misordered exit
    assert outcome.pool_after == outcome.pool_before


async def test_an_outer_block_left_with_a_generator_block_still_open_raises_the_order_error(
    single_pool,
):
    # when: the middle block's order error was caught inside the outer block
    outcome = await outer_block_left_while_a_generator_block_is_open(single_pool)
    # then
    assert isinstance(outcome.middle_error, RuntimeError)
    assert type(outcome.outer_error) is RuntimeError
    assert str(outcome.outer_error) == MISORDERED_EXIT_MESSAGE


async def test_an_outer_block_left_with_a_generator_block_still_open_rolls_back_once(single_pool):
    # when
    outcome = await outer_block_left_while_a_generator_block_is_open(single_pool)
    # then: no RELEASE / ROLLBACK TO for the middle block or the generator's; nothing committed
    assert outcome.controls == ["BEGIN", "SAVEPOINT sp1", "SAVEPOINT sp2", "ROLLBACK"]
    assert outcome.rows == []


async def test_an_outer_block_left_with_a_generator_block_still_open_returns_the_pool(single_pool):
    # when
    outcome = await outer_block_left_while_a_generator_block_is_open(single_pool)
    # then: back at baseline while the generator is still suspended
    assert isinstance(outcome.outer_error, RuntimeError)  # the scenario reached the exit
    assert outcome.pool_while_suspended == outcome.pool_before


async def test_the_generator_closed_after_the_outer_block_sends_no_statement(single_pool):
    # when
    outcome = await outer_block_left_while_a_generator_block_is_open(single_pool)
    # then
    assert outcome.close_error is None
    assert outcome.controls_after_close == outcome.controls


async def test_a_shared_block_around_its_own_broken_off_generator_raises_the_order_error(
    single_pool,
):
    # when: the generator enters the same shared instance in the same task
    outcome = await shared_block_around_its_own_generator(single_pool)
    # then
    assert type(outcome.error) is RuntimeError
    assert str(outcome.error) == MISORDERED_EXIT_MESSAGE


async def test_a_shared_block_around_its_own_broken_off_generator_rolls_back(single_pool):
    # when
    outcome = await shared_block_around_its_own_generator(single_pool)
    # then: no RELEASE for the generator's savepoint, no COMMIT; nothing committed
    assert outcome.controls == ["BEGIN", "SAVEPOINT sp1", "ROLLBACK"]
    assert outcome.rows == []


async def test_a_shared_block_around_its_own_broken_off_generator_returns_the_pool(single_pool):
    # when
    outcome = await shared_block_around_its_own_generator(single_pool)
    # then: back at baseline while the generator is still suspended
    assert type(outcome.error) is RuntimeError  # the scenario reached the misordered exit
    assert outcome.pool_after == outcome.pool_before


async def test_the_generator_of_a_shared_block_closed_afterwards_sends_no_statement(single_pool):
    # when
    outcome = await shared_block_around_its_own_generator(single_pool)
    # then
    assert outcome.close_error is None
    assert outcome.controls_after_close == outcome.controls


# --------------------------------------------------------------------------- generator-held pin
WHERE = pytest.mark.parametrize("where", ["inside", "after"])
WHAT = pytest.mark.parametrize("what", ["write", "block", "stream", "on_commit"])


@WHERE
@WHAT
async def test_a_use_beside_a_suspended_holder_raises_concurrent_query_error(
    single_pool, where, what
):
    # when: inside the `async for` body (a divergence from sync Django) or after its break
    outcome = await write_beside_a_suspended_holder(single_pool, where=where, what=what)
    # then
    assert type(outcome.error) is ConcurrentQueryError
    assert str(outcome.error) == _SUSPENDED_HOLDER_MESSAGE


@WHERE
@WHAT
async def test_a_refused_use_beside_a_suspended_holder_runs_no_hook_and_commits_nothing(
    single_pool, where, what
):
    # when
    outcome = await write_beside_a_suspended_holder(single_pool, where=where, what=what)
    # then: neither the refused use nor the generator's write (rolled back when it was closed)
    assert (outcome.ran, outcome.rows) == ([], [])


@WHERE
@WHAT
async def test_closing_the_generator_after_a_refused_use_returns_the_pool(single_pool, where, what):
    # when
    outcome = await write_beside_a_suspended_holder(single_pool, where=where, what=what)
    # then
    assert isinstance(outcome.error, ConcurrentQueryError)  # the use was refused
    assert outcome.close_error is None
    assert outcome.pool_after_close == outcome.pool_before


async def test_an_outer_generator_cannot_use_the_pin_of_a_suspended_inner_holder(single_pool):
    # when: the outer generator writes while the inner one (holding the outermost block) is suspended
    outcome = await outer_generator_over_a_suspended_inner_holder(single_pool)
    # then
    assert type(outcome.outer_use) is ConcurrentQueryError
    assert str(outcome.outer_use) == _SUSPENDED_HOLDER_MESSAGE


async def test_the_inner_holder_under_an_outer_generator_commits_its_own_write(single_pool):
    # when
    outcome = await outer_generator_over_a_suspended_inner_holder(single_pool)
    # then: only the inner generator's write, in its block
    assert outcome.error is None
    assert (outcome.controls, outcome.rows) == (["BEGIN", "COMMIT"], ["a"])
    assert outcome.pool_after == outcome.pool_before


async def test_statements_inside_the_generator_between_yields_run_in_its_block(single_pool):
    # when
    outcome = await statements_between_yields(single_pool)
    # then: resumed after a yield, the generator is still inside its transaction
    assert outcome.error is None
    assert (outcome.in_transaction_between, outcome.seen_between) == (True, ["a"])


async def test_statements_inside_the_generator_between_yields_commit_with_its_block(single_pool):
    # when
    outcome = await statements_between_yields(single_pool)
    # then
    assert (outcome.controls, outcome.rows) == (["BEGIN", "COMMIT"], ["a", "b"])
    assert outcome.pool_after == outcome.pool_before


async def test_a_step_another_task_runs_inside_the_block_writes_nothing(single_pool):
    # when
    outcome = await second_step_run_by_another_task(single_pool)
    # then: refused, not committed on another connection
    assert type(outcome.foreign) is ConcurrentQueryError
    assert outcome.rows == []
    assert outcome.pool_after == outcome.pool_before


async def test_an_eager_task_created_inside_a_generator_commits_its_own_block(single_pool):
    # when: asyncio.eager_task_factory runs the task's first step inside the generator's frame
    outcome = await eager_task_inside_a_generator(single_pool)
    # then: the generator is not the holder of the task's pin
    assert (outcome.error, outcome.child_error) == (None, None)
    assert (outcome.controls, outcome.rows) == (["BEGIN", "COMMIT"], ["eager"])


async def test_an_eager_task_inside_a_generator_returns_the_pool_and_the_task_factory(
    single_pool,
):
    # when
    outcome = await eager_task_inside_a_generator(single_pool)
    # then
    assert outcome.factory_restored is True
    assert outcome.pool_after == outcome.pool_before


async def test_a_block_opened_in_an_async_context_manager_serves_its_body(single_pool):
    # when
    outcome = await block_in_an_async_context_manager(single_pool)
    # then: the body ran in the block and saw its own write
    assert outcome.error is None
    assert outcome.seen_inside == ["a"]


async def test_a_block_opened_in_an_async_context_manager_commits(single_pool):
    # when
    outcome = await block_in_an_async_context_manager(single_pool)
    # then
    assert (outcome.controls, outcome.rows) == (["BEGIN", "COMMIT"], ["a"])


async def test_a_block_opened_in_an_async_context_manager_returns_the_pool(single_pool):
    # when
    outcome = await block_in_an_async_context_manager(single_pool)
    # then
    assert outcome.error is None  # the scenario ran its block
    assert outcome.pool_after == outcome.pool_before


async def test_after_closing_the_holder_a_statement_borrows_again_and_its_row_is_visible(
    single_pool,
):
    # when
    outcome = await statement_after_the_holder_was_closed(single_pool)
    # then: the generator's "a" rolled back; "outside" was committed on its own (autocommit)
    assert (outcome.close_error, outcome.error) == (None, None)
    assert outcome.in_transaction is False
    assert outcome.rows == ["outside"]
    assert outcome.pool_after == outcome.pool_before


# --------------------------------------------------------------------------- close(timeout)
@pytest.mark.timeout(30)
async def test_close_gives_up_on_an_open_block_with_a_timeout_error(table):
    # when
    outcome = await close_while_block_open(table, give_up_after=0.3)
    # then
    assert isinstance(outcome.close_error, TimeoutError)


@pytest.mark.timeout(30)
async def test_the_block_close_gave_up_on_is_refused_and_commits_nothing(table):
    # when
    outcome = await close_while_block_open(table, give_up_after=0.3)
    # then
    assert isinstance(outcome.block_error, ConcurrentQueryError)
    assert outcome.rows == []
    assert outcome.in_flight == 0


@pytest.mark.timeout(30)
async def test_close_waits_for_an_open_block_that_commits(table):
    # when
    outcome = await close_while_block_open(table, give_up_after=None)
    # then
    assert outcome.closing_seen is True  # close() was under way while the block was open
    assert (outcome.close_error, outcome.block_error) == (None, None)
    assert outcome.rows == ["a", "b"]


# --------------------------------------------------------------------------- helper-frame entry
async def test_an_inner_block_entered_by_a_helper_and_left_directly_is_released_then_committed(
    table,
):
    # when: `await begin()` runs S.__aenter__() in a helper; the caller runs S.__aexit__()
    outcome = await inner_block_entered_by_a_helper_left_directly(table)
    # then: last in, first out - the savepoint is released, the outer block commits every write
    assert outcome.error is None
    assert outcome.controls == ["BEGIN", "SAVEPOINT sp1", "RELEASE SAVEPOINT sp1", "COMMIT"]
    assert outcome.rows == ["a", "b", "c"]


async def test_an_inner_block_entered_by_a_helper_returns_the_pool_to_its_baseline(table):
    # when
    outcome = await inner_block_entered_by_a_helper_left_directly(table)
    # then
    assert outcome.pool_after == outcome.pool_before


# --------------------------------------------------------------------------- unmatched exit
@GENERATOR_ENTRY
@pytest.mark.parametrize("how", ["exit_stack", "helper"])
async def test_a_block_left_without_a_frame_match_around_a_broken_async_for_rolls_back(
    table, how, generator_entry
):
    # when: no exit frame matches the outer record; the task's last record is the generator's
    outcome = await shared_block_left_unmatched_around_a_broken_async_for(
        table, how, generator_entry
    )
    # then: the outer block is left out of nesting order instead of releasing the savepoint
    assert type(outcome.error) is RuntimeError
    assert str(outcome.error) == MISORDERED_EXIT_MESSAGE
    assert outcome.controls == ["BEGIN", "SAVEPOINT sp1", "ROLLBACK"]
    assert outcome.rows == []


@GENERATOR_ENTRY
@pytest.mark.parametrize("how", ["exit_stack", "helper"])
async def test_the_generator_closed_after_an_unmatched_exit_sends_nothing(
    table, how, generator_entry
):
    # when
    outcome = await shared_block_left_unmatched_around_a_broken_async_for(
        table, how, generator_entry
    )
    # then
    assert outcome.close_error is None
    assert outcome.controls_after_close == outcome.controls


@GENERATOR_ENTRY
@pytest.mark.parametrize("how", ["exit_stack", "helper"])
async def test_an_unmatched_exit_around_a_broken_async_for_returns_the_pool_to_its_baseline(
    table, how, generator_entry
):
    # when
    outcome = await shared_block_left_unmatched_around_a_broken_async_for(
        table, how, generator_entry
    )
    # then
    assert outcome.pool_after == outcome.pool_before


# --------------------------------------------------------------------------- consumed inside a block
async def test_a_loop_body_inside_an_enclosing_block_writes_in_its_transaction_and_commits(table):
    # when: the documented workaround - an outer block around `async with aclosing(gen())`
    outcome = await loop_body_inside_an_enclosing_block(table)
    # then: the generator's block is a savepoint; every write of the loop body commits
    assert outcome.error is None
    assert outcome.controls == ["BEGIN", "SAVEPOINT sp1", "RELEASE SAVEPOINT sp1", "COMMIT"]
    assert outcome.rows == ["r1", "r2"]


async def test_a_loop_body_inside_an_enclosing_block_returns_the_pool_to_its_baseline(table):
    # when
    outcome = await loop_body_inside_an_enclosing_block(table)
    # then
    assert outcome.pool_after == outcome.pool_before


async def test_a_generator_entering_through_an_exit_stack_consumed_inside_the_block_commits(table):
    # when: the generator's own exit (from AsyncExitStack.__aexit__) runs while it is running
    outcome = await generator_with_an_exit_stack_consumed_inside_a_shared_block(table)
    # then: a plain nested block - savepoint released, the outer block commits every write
    assert outcome.error is None
    assert outcome.controls == ["BEGIN", "SAVEPOINT sp1", "RELEASE SAVEPOINT sp1", "COMMIT"]
    assert outcome.rows == ["a", "g", "r1", "r2"]


async def test_a_generator_with_an_exit_stack_consumed_inside_the_block_returns_the_pool(table):
    # when
    outcome = await generator_with_an_exit_stack_consumed_inside_a_shared_block(table)
    # then
    assert outcome.pool_after == outcome.pool_before


# --------------------------------------------------------------------------- own generator, later block
@pytest.mark.parametrize("entry", ["direct", "exit_stack", "helper"])
async def test_closing_the_tasks_own_generator_inside_a_later_block_marks_the_transaction(
    table, entry
):
    # when: the generator's exit matches its record by frame (direct) or not at all (exit_stack,
    # helper)
    outcome = await own_generator_closed_inside_a_later_block(table, entry)
    # then: the generator's record is left out of nesting order - "c" is refused, all rolled back
    assert outcome.close_error is None
    assert type(outcome.after_close) is TransactionManagementError
    assert type(outcome.error) is TransactionManagementError
    assert outcome.controls == ["BEGIN", "SAVEPOINT sp1", "SAVEPOINT sp2", "ROLLBACK"]
    assert outcome.rows == []


@pytest.mark.parametrize("entry", ["direct", "exit_stack", "helper"])
async def test_closing_the_tasks_own_generator_inside_a_later_block_returns_the_pool(table, entry):
    # when
    outcome = await own_generator_closed_inside_a_later_block(table, entry)
    # then
    assert outcome.pool_after == outcome.pool_before

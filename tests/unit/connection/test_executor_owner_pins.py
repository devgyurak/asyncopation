"""The owner of a block keeps it after a Context write-back dropped its mapping entry (review R1 of
#22): hooks, nested blocks, child tasks and a second block on the alias behave as before the drop.
The record of open pins keyed by the owner task's Context (`_live_pins`) empties again whatever
way a block ends, never matches a task by a reused id, and never keeps a task alive (ADR-0011
Decision 5)."""

import pytest

from asyncopation import ConcurrentQueryError
from tests.support.executors.context_writers import WRITERS
from tests.support.executors.ops import OWNER_MESSAGE
from tests.support.executors.owner_pins import (
    CLOSED_MESSAGE,
    DRIVERS_CLOSED_MESSAGE,
    abandoned_owner_is_collectable,
    abandoned_task_holding_an_open_pin,
    abandoned_task_kept_by_the_error_handler,
    child_task_after_a_repair,
    child_task_created_right_after_a_drop,
    closed_entry_written_back_over_a_sibling_s_pin,
    context_of_a_collected_owner_with_a_live_pin,
    current_executor_from_a_thread,
    drivers_closed_after_a_drop,
    entry_under_the_context_id,
    live_pins_after_an_exit_in_another_task,
    live_pins_after_blocks_end,
    live_pins_around_a_block,
    nested_block_after_a_drop,
    older_executor_untracked_under_the_newer_pin_s_key,
    on_commit_after_a_drop,
    owner_nests_under_a_closed_stale_entry,
    pin_whose_context_dict_was_popped_before_the_store,
    pinned_snapshot_with_an_entry_under_the_context_id,
    same_alias_block_after_a_drop,
    same_alias_block_with_an_exhausted_pool,
    sibling_pinned_during_the_pool_wait,
    sibling_query_after_a_drop,
    stale_reference_dropped_under_the_newer_pin_s_key,
    thread_view_of_a_pin,
)


@pytest.mark.parametrize("writer", WRITERS)
async def test_on_commit_after_a_drop_runs_at_the_commit_not_at_once(execenv, writer):
    # when: the owner registers a hook after a sibling's write-back dropped its entry
    after = await on_commit_after_a_drop(execenv, writer)
    # then: deferred to the commit of the owner's block
    assert (after.errors.writer, after.errors.owner) == (None, None)
    assert (after.ran_when_registered, after.ran_after_block) == ([], ["hook"])


@pytest.mark.parametrize("writer", WRITERS)
async def test_a_nested_block_after_a_drop_reuses_the_owner_s_pin(execenv, writer):
    # when
    after = await nested_block_after_a_drop(execenv, writer)
    # then: the same executor, no second connection
    assert (after.errors.writer, after.errors.owner) == (None, None)
    assert (after.same_executor, after.borrowed) == (True, False)


@pytest.mark.parametrize("writer", WRITERS)
async def test_a_nested_block_after_a_drop_puts_the_entry_back_into_the_context(execenv, writer):
    # when
    after = await nested_block_after_a_drop(execenv, writer)
    # then: tasks created from now on inherit the pin again
    assert after.entry_restored is True


@pytest.mark.parametrize("writer", WRITERS)
async def test_a_child_task_created_after_the_owner_s_next_statement_gets_the_owner_error(
    execenv, writer
):
    # when: the owner's statement repaired its entry, then the owner created a child task
    after = await child_task_after_a_repair(execenv, writer)
    # then: the child is refused instead of borrowing outside the transaction
    assert (after.errors.writer, after.errors.owner) == (None, None)
    assert type(after.child_error) is ConcurrentQueryError
    assert str(after.child_error) == OWNER_MESSAGE


@pytest.mark.parametrize("who", ["writer_task", "third_task"])
@pytest.mark.parametrize("writer", WRITERS)
async def test_a_block_on_the_owner_s_alias_after_a_drop_is_refused(execenv, writer, who):
    # when: the owner's entry is not in the shared context when the other task opens its block
    after = await same_alias_block_after_a_drop(execenv, writer, who)
    # then
    assert type(after.refused) is ConcurrentQueryError
    assert (after.errors.writer, after.errors.owner, after.errors.third) == (None, None, None)


@pytest.mark.parametrize("writer", WRITERS)
async def test_a_block_on_the_owner_s_alias_after_a_drop_is_refused_before_the_pool_checkout(
    execenv, writer
):
    # when: the pool has no connection left (the owner holds it)
    refused = await same_alias_block_with_an_exhausted_pool(execenv, writer)
    # then: refused at once, without waiting for a connection
    assert (refused.errors.writer, refused.errors.owner) == (None, None)
    assert type(refused.error) is ConcurrentQueryError
    assert (refused.checkout_attempted, refused.released) == (False, [True])


@pytest.mark.parametrize("who", ["writer_task", "third_task"])
@pytest.mark.parametrize("writer", WRITERS)
async def test_a_sibling_s_pin_is_never_the_task_s_own_after_a_drop(execenv, writer, who):
    # when
    after = await same_alias_block_after_a_drop(execenv, writer, who)
    # then: the sibling's open pin (same Context) is found, but not as the task's own
    assert after.own_pin_of_attempter is None


@pytest.mark.parametrize("who", ["writer_task", "third_task"])
@pytest.mark.parametrize("writer", WRITERS)
async def test_the_owner_keeps_its_pin_when_a_block_on_its_alias_is_refused_after_a_drop(
    execenv, writer, who
):
    # when
    after = await same_alias_block_after_a_drop(execenv, writer, who)
    # then: the refused block never took a connection (refused at entry); only the owner's
    # connection was handed out, and returned
    assert after.owner_still_mine is True
    assert after.released == [True]


async def test_live_pins_holds_an_open_block_and_is_empty_after_it(execenv):
    # when
    pins = await live_pins_around_a_block()
    # then
    assert len(pins.inside) == 1
    assert pins.after == {}


async def test_live_pins_is_empty_after_a_block_exited_in_another_task(execenv):
    # when: an async generator holding the pin is finalized by another task
    pins = await live_pins_after_an_exit_in_another_task()
    # then
    assert len(pins.inside) == 1
    assert pins.after == {}


async def test_live_pins_is_empty_after_an_abandoned_task_holding_a_pin_was_collected(execenv):
    # when
    abandoned = await abandoned_task_holding_an_open_pin(execenv)
    # then
    assert len(abandoned.inside) == 1
    assert (abandoned.settled, abandoned.after, abandoned.in_flight) == (True, {}, 0)


async def test_the_connection_of_an_abandoned_task_comes_back_while_an_error_handler_keeps_the_task(
    execenv,
):
    # when
    abandoned = await abandoned_task_kept_by_the_error_handler(execenv)
    # then
    assert abandoned.kept == ["Task was destroyed but it is pending!"]
    assert abandoned.returned is True
    assert execenv.default.released == [True]


@pytest.mark.parametrize("owner_kind", ["other_context", "dead"])
async def test_an_entry_under_a_reused_context_id_is_not_taken_for_the_task_s_own_pin(
    execenv, owner_kind
):
    # when: the entry under this task's Context id points at a pin whose owner does not run in
    # that Context (or is gone)
    seen = await entry_under_the_context_id(execenv, owner_kind)
    # then: this task borrows, as without the entry
    assert seen.own_pin is None
    assert (seen.current_is_foreign, seen.current_pinned) == (False, False)


@pytest.mark.parametrize("owner_kind", ["other_context", "dead"])
async def test_an_entry_under_a_reused_context_id_is_not_taken_for_a_sibling_s_pin(
    execenv, owner_kind
):
    # when
    seen = await entry_under_the_context_id(execenv, owner_kind)
    # then: this task's block is opened on a connection of its own, not refused
    assert (seen.pin_error, seen.pin_was_foreign) == (None, False)


async def test_the_foreign_pin_of_the_dead_case_has_lost_its_owner(execenv):
    # when
    seen = await entry_under_the_context_id(execenv, "dead")
    # then: the scenario is what it claims (the owner task was collected, its pin still open)
    assert seen.owner_gone is True


@pytest.mark.parametrize("shape", ["nested", "gather"])
async def test_live_pins_is_empty_again_once_the_blocks_ended(execenv, shape):
    # when
    pins = await live_pins_after_blocks_end(shape)
    # then: the `if _live_pins` fast path is off again
    assert pins.after == {}


async def test_live_pins_holds_one_entry_for_nested_blocks_of_one_task(execenv):
    # when
    pins = await live_pins_after_blocks_end("nested")
    # then: one task, two aliases
    assert list(map(len, pins.inside.values())) == [2]


async def test_a_task_abandoned_with_an_open_pin_is_collectable(execenv):
    # when: the task is never resumed and nothing else references it
    collected = await abandoned_owner_is_collectable(execenv)
    # then: neither the pin nor the per-task record keeps it alive
    assert collected is True


async def test_the_context_of_a_task_abandoned_with_an_open_pin_is_collectable(execenv):
    # when
    abandoned = await abandoned_task_holding_an_open_pin(execenv)
    # then: the per-task record is keyed by the Context's id, never by the Context itself
    assert abandoned.context_collected is True


@pytest.mark.parametrize("who", ["writer_task", "third_task"])
@pytest.mark.parametrize("writer", WRITERS)
async def test_a_sibling_s_query_on_the_owner_s_alias_after_a_drop_is_refused(execenv, writer, who):
    # when: a task of the shared Context queries the alias of the owner's open block, whose entry
    # a write-back dropped
    seen = await sibling_query_after_a_drop(execenv, writer, who)
    # then: refused as while the entry was visible, never a silent borrow; the owner keeps its pin
    assert (seen.errors.writer, seen.errors.owner, seen.errors.third) == (None, None, None)
    assert type(seen.error) is ConcurrentQueryError
    assert seen.owner_still_mine is True


@pytest.mark.parametrize("writer", WRITERS)
async def test_a_sibling_pin_opened_and_erased_during_the_pool_wait_is_refused_after_the_checkout(
    execenv, writer
):
    # when: X passed the entry check and waited in the pool; Y pinned meanwhile and a write-back
    # erased Y's entry before X got its connection
    seen = await sibling_pinned_during_the_pool_wait(execenv, writer)
    # then: X is refused after the checkout, Y keeps its block, every connection went back
    assert seen.entry_erased is True
    assert seen.errors == (None, None)
    assert type(seen.x_error) is ConcurrentQueryError
    assert (seen.y_still_pinned, seen.released) == (True, [True, True])
    # X's connection was back in the pool when the refusal reached it; Y's still held
    assert seen.released_at_refusal == [False, True]


@pytest.mark.parametrize("writer", WRITERS)
async def test_a_block_on_the_alias_is_refused_when_a_write_back_restored_a_closed_entry_over_a_sibling_s_open_pin(
    execenv, writer
):
    # when: the shared mapping holds a closed pin of the alias, put back over the entry of a
    # sibling's open block
    seen = await closed_entry_written_back_over_a_sibling_s_pin(execenv, writer)
    # then: refused at entry (no checkout), the sibling keeps its block
    assert seen.closed_entry_back is True
    assert seen.errors == (None, None)
    assert type(seen.error) is ConcurrentQueryError
    assert (seen.checkout_attempted, seen.y_still_pinned) == (False, True)


@pytest.mark.parametrize("writer", WRITERS)
async def test_after_a_drop_an_owner_whose_drivers_were_closed_gets_the_drivers_closed_error(
    execenv, writer
):
    # when: `close()` gave up on the owner's pin after a write-back dropped its entry
    seen = await drivers_closed_after_a_drop(execenv, writer)
    # then: the owner's statement is refused with the drivers-closed error, not borrowed
    assert seen.errors.writer is None
    assert type(seen.statement_error) is ConcurrentQueryError
    assert str(seen.statement_error) == DRIVERS_CLOSED_MESSAGE


@pytest.mark.parametrize("writer", WRITERS)
async def test_the_owner_nesting_under_a_closed_stale_entry_reuses_its_pin(execenv, writer):
    # when: a write-back put a closed pin over the owner's open entry, then the owner nests
    seen = await owner_nests_under_a_closed_stale_entry(execenv, writer)
    # then: its own pin (the per-Context record is asked before the mapping): no second connection
    assert (seen.stale_over_mine, seen.owner_error) == (True, None)
    assert (seen.borrowed, seen.same_executor) == (False, True)


@pytest.mark.parametrize("writer", WRITERS)
async def test_limit_a_task_created_between_a_drop_and_the_owner_s_next_statement_borrows(
    execenv, writer
):
    # when: the owner creates a child task right after the drop, before asking for its executor
    seen = await child_task_created_right_after_a_drop(execenv, writer)
    # then: documented limit - the child inherits no pin (its own Context) and borrows
    assert (seen.errors.writer, seen.errors.owner) == (None, None)
    assert (seen.child_error, seen.child_pinned) == (None, False)


async def test_pinned_snapshot_does_not_repair_a_pin_whose_owner_was_collected_under_a_reused_id(
    execenv,
):
    # when: the row under this task's Context id points at an open pin whose owner was collected
    seen = await pinned_snapshot_with_an_entry_under_the_context_id(execenv, "dead")
    # then: not this Context's pin - the snapshot neither repairs nor reports it
    assert seen.owner_gone is True
    assert (seen.repaired, seen.snapshot_has_other) == (False, False)


async def test_pinned_snapshot_does_not_repair_a_pin_of_another_context_under_a_reused_id(execenv):
    # when: the row under this task's Context id points at an open pin of another Context
    seen = await pinned_snapshot_with_an_entry_under_the_context_id(execenv, "other_context")
    # then
    assert (seen.repaired, seen.snapshot_has_other) == (False, False)


async def test_a_pin_keeps_its_row_when_its_context_dict_was_dropped_before_the_store(execenv):
    # when: a row's callback deleted the per-Context dict between `setdefault` and the store
    row = await pin_whose_context_dict_was_popped_before_the_store()
    # then: the dict was bound again, the owner finds its pin through the row
    assert (row.rows_inside, row.own_pin_found) == (1, True)


@pytest.mark.parametrize("how", ["to_thread", "run_in_executor"])
async def test_current_executor_in_a_thread_with_a_copied_context_returns_the_open_pin(
    execenv, how
):
    # when: a worker thread (no running loop) asks for the executor of the block's alias
    is_mine, error = await current_executor_from_a_thread("default", how)
    # then: the block's executor (its use there is refused by the owner check), no exception
    assert (is_mine, error) == (True, None)


@pytest.mark.parametrize(
    ("state", "message"),
    [("open", OWNER_MESSAGE), ("closed", CLOSED_MESSAGE)],
    ids=["open", "closed"],
)
async def test_a_thread_is_never_the_owner_of_a_pin_in_its_copied_context(execenv, state, message):
    # when: a worker thread (no running loop) runs in a copy of the Context holding the pin
    view = await thread_view_of_a_pin(execenv, state)
    # then: no task owns it there - its use is refused, and the lookup returns the pin (a closed
    # one too: an error on use, never a silent borrow)
    assert view.is_owner is False
    assert (type(view.check_error), str(view.check_error)) == (ConcurrentQueryError, message)
    assert view.current_is_pin is True


async def test_an_older_executor_s_untrack_keeps_a_newer_pin_s_row_under_the_same_key(execenv):
    # when: an older executor under this Context's id (a reused id) is untracked
    row = await older_executor_untracked_under_the_newer_pin_s_key(execenv)
    # then: only its own row could go; the newer pin's row stays
    assert (row.row_kept, row.own_pin_found) == (True, True)


async def test_a_stale_reference_s_callback_keeps_a_newer_pin_s_row_under_the_same_key(execenv):
    # when: the callback of a reference that is not the current row's runs for the same key
    row = await stale_reference_dropped_under_the_newer_pin_s_key(execenv)
    # then
    assert (row.row_kept, row.own_pin_found) == (True, True)


async def test_the_context_of_a_collected_owner_is_collectable_while_its_pin_lives(execenv):
    # when: the owner task was collected; its executor is still referenced
    owner_gone, context_gone = await context_of_a_collected_owner_with_a_live_pin(execenv)
    # then: the executor holds its owner's Context weakly only
    assert (owner_gone, context_gone) == (True, True)

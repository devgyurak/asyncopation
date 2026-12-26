"""`SendSignal` with two async receivers that open `async_atomic` blocks (review M1 of #22).

Django's `Signal.asend` runs the async receivers of one send in `TaskGroup` children that share ONE
copy of the caller's context, and copies that context back into the caller's afterwards
(`_run_parallel`). A receiver's block on one alias must neither drop a sibling's block on another
alias nor leave a closed pin in the caller's context. A sibling receiver sees an open block of
another receiver on the same alias (one context): that limitation is documented in ADR-0013
Decision 10, not fixed.

Review R1: a receiver awaiting code that copies the shared context and writes the copy back (a
nested `Signal.asend`, `sync_to_async`) must neither take a sibling receiver's open block away from
it (drop) nor bring a sibling's closed block back into the caller's context (revive)."""

import asyncio

import pytest

from asyncopation import ConcurrentQueryError
from tests.support.engine.signal_contexts import (
    ReceiverFailed,
    cancelled_send_after_a_reviving_write_back,
    child_with_an_inherited_pin_closed_during_its_send,
    delete_core_in_a_receiver_after_a_sibling_s_write_back,
    leaked_receiver_block_over_the_owner_s_entry,
    pinned_snapshot_after_two_drops,
    raising_receiver_after_a_reviving_write_back,
    receiver_block_closed_before_a_sibling_receiver_s_write_back,
    receiver_block_left_while_a_sibling_waits,
    receiver_block_while_a_sibling_receiver_writes_back,
    receiver_leaves_its_pin_open_after_the_send,
    receiver_queries_the_alias_of_a_sibling_s_dropped_block,
    receivers_in_blocks_on_the_same_alias,
    receivers_in_blocks_on_two_aliases,
    send_from_a_context_shared_with_a_pinning_sibling,
    send_from_a_task_with_an_inherited_closed_pin,
    send_with_a_closed_pin_of_this_context,
    sibling_pin_closed_elsewhere_during_the_send,
    sibling_queries_inside_a_receiver_s_block,
    sibling_receiver_queries_a_revived_closed_pin,
    sibling_s_pin_dropped_before_the_send,
    sibling_s_two_pins_dropped_before_the_send,
    stale_closed_entry_over_the_caller_s_pin,
    sync_receiver_next_to_a_receiver_s_block,
    two_aliases_dropped_before_the_send,
    user_awaited_asend_after_a_closed_block_written_back,
    weak_receiver_dropped_in_its_first_call,
)
from tests.support.executors.context_writers import PARALLEL_RECEIVERS, RECEIVER_TASKS, WRITERS
from tests.support.executors.ops import OWNER_MESSAGE


@PARALLEL_RECEIVERS
async def test_receivers_in_blocks_on_two_aliases_each_keep_their_own_pinned_executor(compile_env):
    # when: both receivers wait in the pool after reading the shared mapping, then both enter
    record = await receivers_in_blocks_on_two_aliases(compile_env)
    # then
    assert record.error is None
    assert record.same_after_peer_entered == {"default": True, "other": True}


@PARALLEL_RECEIVERS
async def test_receivers_in_blocks_on_two_aliases_never_run_their_block_in_autocommit(compile_env):
    # when
    record = await receivers_in_blocks_on_two_aliases(compile_env)
    # then: no block silently lost its pinned executor to the sibling's entry
    assert record.pinned_after_peer_entered == {"default": True, "other": True}


@PARALLEL_RECEIVERS
async def test_a_receiver_s_block_left_while_a_sibling_waits_does_not_reach_the_caller(compile_env):
    # when
    after = await receiver_block_left_while_a_sibling_waits(compile_env)
    # then: the closed pin of `default` was not copied back into the caller's context
    assert after.error is None
    assert after.default_pinned is False


@PARALLEL_RECEIVERS
async def test_the_caller_queries_its_alias_after_a_receiver_s_block_ended_while_a_sibling_waited(
    compile_env,
):
    # when
    after = await receiver_block_left_while_a_sibling_waits(compile_env)
    # then: no ConcurrentQueryError from a resurrected, closed pin
    assert (after.query_error, after.rows) == (None, [(1,)])


@PARALLEL_RECEIVERS
async def test_a_receiver_s_open_block_is_visible_to_its_sibling_receiver(compile_env):
    # when: the sibling queries `default` while the first receiver's block on it is open
    seen = await sibling_queries_inside_a_receiver_s_block(compile_env)
    # then: one shared context, so the sibling sees the block's pin and is refused
    # (documented limitation, ADR-0013 Decision 10)
    assert seen.sibling_saw_pinned is True
    assert type(seen.sibling_error) is ConcurrentQueryError
    assert seen.signal_error is None


@PARALLEL_RECEIVERS
async def test_two_receivers_opening_blocks_on_the_same_alias_refuse_the_second(compile_env):
    # when: both receivers waited in the pool before either set the shared mapping
    record = await receivers_in_blocks_on_the_same_alias(compile_env)
    # then: the second is refused (as a block of another task), the first was still pinned when
    # that happened, and the refused receiver gave its connection back
    assert type(record.error) is ConcurrentQueryError
    assert (record.first_stayed_pinned, record.released) == (True, [True, True])
    assert record.released_at_refusal == [False, True]


@PARALLEL_RECEIVERS
@pytest.mark.parametrize("writer", WRITERS)
async def test_a_receiver_s_block_keeps_its_pinned_executor_across_a_sibling_s_write_back(
    compile_env, writer
):
    # when: the sibling's writer copied the shared context before the block was opened and wrote
    # the copy back while it is open
    sent = await receiver_block_while_a_sibling_receiver_writes_back(compile_env, writer)
    # then
    assert (sent.send_error, sent.owner.writer_error, sent.owner.block_error) == (None, None, None)
    assert (sent.owner.still_mine, sent.owner.pinned_now) == (True, True)


@PARALLEL_RECEIVERS
@pytest.mark.parametrize("writer", WRITERS)
async def test_a_receiver_s_statement_after_a_sibling_s_write_back_runs_in_its_own_block(
    compile_env, writer
):
    # when
    sent = await receiver_block_while_a_sibling_receiver_writes_back(compile_env, writer)
    # then: no new connection, so the statement ran inside the block's BEGIN / COMMIT
    assert sent.owner.statement_borrowed is False
    assert compile_env.other.borrows == 1


@PARALLEL_RECEIVERS
@pytest.mark.parametrize("in_block", [False, True], ids=["caller_unpinned", "caller_in_block"])
@pytest.mark.parametrize("writer", WRITERS)
async def test_a_receiver_s_closed_block_written_back_by_a_sibling_does_not_reach_the_caller(
    compile_env, writer, in_block
):
    # when: the sibling's copy was taken while the block was open, written back after it closed
    after = await receiver_block_closed_before_a_sibling_receiver_s_write_back(
        compile_env, writer, in_block
    )
    # then: the caller's context has no pinned executor for `other`
    assert (after.send_error, after.writer_error) == (None, None)
    assert after.other_pinned is False


@PARALLEL_RECEIVERS
@pytest.mark.parametrize("in_block", [False, True], ids=["caller_unpinned", "caller_in_block"])
@pytest.mark.parametrize("writer", WRITERS)
async def test_the_caller_queries_an_alias_whose_receiver_block_a_sibling_wrote_back(
    compile_env, writer, in_block
):
    # when
    after = await receiver_block_closed_before_a_sibling_receiver_s_write_back(
        compile_env, writer, in_block
    )
    # then: no ConcurrentQueryError from the revived, closed pin
    assert (after.query_error, after.rows) == (None, [(1,)])


async def test_a_sync_receiver_does_not_take_an_async_receiver_s_block_away(compile_env):
    # when: Django awaits the sync receivers (through `sync_to_async`) before the async ones
    seen = await sync_receiver_next_to_a_receiver_s_block(compile_env)
    # then
    assert seen.after.send_error is None
    assert (seen.sync_ran, seen.still_mine, seen.statement_borrowed) == (True, True, False)


async def test_a_sync_receiver_next_to_a_receiver_s_block_leaves_the_caller_unpinned(compile_env):
    # when
    seen = await sync_receiver_next_to_a_receiver_s_block(compile_env)
    # then
    assert seen.after.other_pinned is False
    assert (seen.after.query_error, seen.after.rows) == (None, [(1,)])


async def test_a_sibling_s_block_opened_during_the_send_stays_in_the_shared_context(compile_env):
    # when: the caller's context is shared with a task that opens a block during the send
    after = await send_from_a_context_shared_with_a_pinning_sibling(compile_env)
    # then: the send's write-back does not take the open block out of the shared mapping, so a
    # task created afterwards still sees it (and is refused instead of borrowing)
    assert (after.send_error, after.sibling_error) == (None, None)
    assert after.opened_in_mapping is True
    assert type(after.child_query_error) is ConcurrentQueryError


async def test_a_sibling_s_block_left_during_the_send_is_not_brought_back(compile_env):
    # when: the sibling's block was open when the send started and left during it
    after = await send_from_a_context_shared_with_a_pinning_sibling(compile_env)
    # then: the closed pin is not in the shared mapping; the caller's query borrows
    assert (after.send_error, after.sibling_error) == (None, None)
    assert (after.closed_pinned, after.query_error) == (False, None)


async def test_an_inherited_closed_pin_stays_in_the_caller_s_context_across_a_send(compile_env):
    # when: a receiver pinned the alias of the caller's inherited, closed pin during the send
    after = await send_from_a_task_with_an_inherited_closed_pin(compile_env)
    # then: the caller still holds the closed pin (ADR-0001 Decision 5): its query is refused
    # instead of silently borrowing
    assert (after.send_error, after.receiver_pinned) == (None, True)
    assert after.still_x is True
    assert type(after.query_error) is ConcurrentQueryError


@PARALLEL_RECEIVERS
@pytest.mark.parametrize("writer", WRITERS)
async def test_a_receiver_s_query_on_the_alias_of_a_sibling_s_dropped_block_is_refused(
    compile_env, writer
):
    # when: the receiver's own write-back dropped its sibling's entry, then it queries that alias
    seen = await receiver_queries_the_alias_of_a_sibling_s_dropped_block(compile_env, writer)
    # then: refused as while the entry was visible, never a silent borrow
    assert seen.send_error is None
    assert type(seen.query_error) is ConcurrentQueryError


async def test_an_inherited_pin_whose_block_closed_during_the_send_still_raises_afterwards(
    compile_env,
):
    # when: a child task inherited its parent's open pin, and the parent's block closed while
    # the child's send ran
    after = await child_with_an_inherited_pin_closed_during_its_send(compile_env)
    # then: the child still holds the closed pin (ADR-0001 Decision 5), never a borrow
    assert after.send_error is None
    assert (after.still_x, after.x_closed) == (True, True)
    assert type(after.query_error) is ConcurrentQueryError


@PARALLEL_RECEIVERS
@pytest.mark.parametrize("in_block", [False, True], ids=["caller_unpinned", "caller_in_block"])
@pytest.mark.parametrize("writer", WRITERS)
async def test_a_user_awaited_asend_leaves_a_revived_closed_pin_and_the_next_query_raises(
    compile_env, writer, in_block
):
    # when: the user awaits `Signal.asend` themselves (no `SendSignal` around it)
    after = await user_awaited_asend_after_a_closed_block_written_back(
        compile_env, writer, in_block
    )
    # then: the documented limit (ADR-0013 Decision 10) - loud, never a silent borrow
    assert (after.send_error, after.writer_error) == (None, None)
    assert after.other_pinned is True
    assert (type(after.query_error), after.rows) == (ConcurrentQueryError, [])


async def test_a_pin_of_this_context_closed_before_the_send_stays_in_the_caller_s_context(
    compile_env,
):
    # when: the caller's mapping holds a closed pin of its own Context (the block was exited by a
    # finalizer in another task), and a receiver pins that alias during the send and leaves
    after = await send_with_a_closed_pin_of_this_context(compile_env)
    # then: the closed entry is kept, so the caller's query raises instead of borrowing
    assert (after.closed_entry_before, after.z_of_this_context) == (True, True)
    assert (after.send_error, after.receiver_pinned) == (None, True)
    assert after.z_in_mapping is True
    assert type(after.query_error) is ConcurrentQueryError


@PARALLEL_RECEIVERS
# -- third review of #22 ---------------------------------------------------------------------------
@pytest.mark.parametrize("writer", WRITERS)
async def test_a_raising_receiver_s_send_still_merges_the_caller_s_pins(compile_env, writer):
    # when: a receiver raises after its write-back put a sibling's closed pin back
    after = await raising_receiver_after_a_reviving_write_back(compile_env, writer)
    # then: the send's error propagates, and the closed pin did not reach the caller's context
    assert type(after.send_error) is ReceiverFailed
    assert after.other_pinned is False
    assert (after.query_error, after.rows) == (None, [(1,)])


@PARALLEL_RECEIVERS
@pytest.mark.parametrize("writer", WRITERS)
async def test_a_cancelled_send_still_merges_the_caller_s_pins(compile_env, writer):
    # when: the caller is cancelled during the send, after a reviving write-back
    after = await cancelled_send_after_a_reviving_write_back(compile_env, writer)
    # then
    assert type(after.send_error) is asyncio.CancelledError
    assert after.other_pinned is False
    assert (after.query_error, after.rows) == (None, [(1,)])


async def test_a_weak_receiver_that_dies_during_the_first_send_is_not_called_by_the_second(
    compile_env,
):
    # when: two sends of one core; the receiver dropped its last strong reference in the first
    calls = await weak_receiver_dropped_in_its_first_call(compile_env)
    # then: the first send's answer is not kept alive across the next request
    assert calls == ["called"]


@PARALLEL_RECEIVERS
@pytest.mark.parametrize("writer", WRITERS)
async def test_a_delete_s_receivers_see_the_caller_s_pin_after_a_sibling_s_write_back(
    compile_env, writer
):
    # when: a delete-like core runs in a receiver; a sibling receiver's write-back dropped the
    # core's entry while its statement was in flight
    seen = await delete_core_in_a_receiver_after_a_sibling_s_write_back(compile_env, writer)
    # then: the delete's own receivers are refused on its alias (no borrow, no second transaction)
    assert (seen.entry_before_send, seen.core_error) == (False, None)
    assert type(seen.query_error) is ConcurrentQueryError
    assert type(seen.block_error) is ConcurrentQueryError


@RECEIVER_TASKS
async def test_the_owner_s_query_runs_on_its_own_pin_when_a_leaked_block_replaced_its_entry(
    compile_env,
):
    # when: a write-back put another task's leaked, open block over the owner's entry
    seen = await leaked_receiver_block_over_the_owner_s_entry(compile_env)
    # then: the owner's own pin wins (as in pin()), its query is not refused
    assert seen.entry_was_foreign is True
    assert (seen.current_is_mine, seen.query_error) == (True, None)
    assert seen.entry_repaired is True


async def test_an_inherited_pin_under_a_reused_context_id_still_raises_after_the_send(compile_env):
    # when: X's Context id looks like the child's own (a reused id), X closed during the send
    after = await child_with_an_inherited_pin_closed_during_its_send(compile_env, reused_id=True)
    # then: told apart by identity: the child keeps X (ADR-0001 Decision 5)
    assert (after.send_error, after.still_x) == (None, True)
    assert type(after.query_error) is ConcurrentQueryError


async def test_limit_a_receiver_s_pin_left_open_after_the_send_stays_visible_to_the_caller(
    compile_env,
):
    # when: a receiver returns with its block still open (a suspended async generator)
    left = await receiver_leaves_its_pin_open_after_the_send(compile_env)
    # then: documented limit - the caller sees another task's open block and is refused
    assert (left.send_error, left.other_pinned) == (None, True)
    assert type(left.query_error) is ConcurrentQueryError


@PARALLEL_RECEIVERS
@pytest.mark.parametrize("writer", WRITERS)
async def test_limit_a_sibling_receiver_s_query_on_a_revived_closed_pin_raises(compile_env, writer):
    # when: inside one send, a write-back revived a closed pin, and another receiver queries it
    seen = await sibling_receiver_queries_a_revived_closed_pin(compile_env, writer)
    # then: documented limit - loud (ConcurrentQueryError), never a silent borrow
    assert (seen.send_error, seen.writer_error, seen.saw_closed_entry) == (None, None, True)
    assert type(seen.query_error) is ConcurrentQueryError


@RECEIVER_TASKS
# -- fourth review of #22 --------------------------------------------------------------------------
@pytest.mark.parametrize("writer", WRITERS)
async def test_a_send_s_receivers_see_the_caller_s_pin_under_a_stale_closed_entry(
    compile_env, writer
):
    # when: a write-back put a closed pin over the caller's open entry, then the caller sends
    seen = await stale_closed_entry_over_the_caller_s_pin(compile_env, writer)
    # then: the pre-send repair put the caller's pin back: its receivers are refused as another
    # task (no borrow, no independent block)
    assert (seen.scenario, seen.send_error) == (True, None)
    assert type(seen.errors["query other"]) is ConcurrentQueryError
    assert str(seen.errors["query other"]) == OWNER_MESSAGE
    assert type(seen.errors["block other"]) is ConcurrentQueryError


@RECEIVER_TASKS
@pytest.mark.parametrize("writer", WRITERS)
async def test_a_send_s_receivers_see_both_of_the_caller_s_dropped_pins(compile_env, writer):
    # when: a write-back dropped the caller's entries of two aliases, then the caller sends
    seen = await two_aliases_dropped_before_the_send(compile_env, writer)
    # then: refused on both (`run_core` itself repairs `default`; `other` is the pre-send
    # repair's - see the two tests below for every alias)
    assert (seen.scenario, seen.send_error) == (True, None)
    assert type(seen.errors["query default"]) is ConcurrentQueryError
    assert type(seen.errors["query other"]) is ConcurrentQueryError
    assert type(seen.errors["block default"]) is ConcurrentQueryError
    assert type(seen.errors["block other"]) is ConcurrentQueryError


@pytest.mark.parametrize("writer", WRITERS)
async def test_a_send_s_receivers_see_a_sibling_s_dropped_pin_of_the_caller_s_context(
    compile_env, writer
):
    # when: a write-back dropped the entry of a sibling's open pin (same Context); the caller,
    # with no pin of its own, sends
    seen = await sibling_s_pin_dropped_before_the_send(compile_env, writer)
    # then: the pins of the Context are repaired, not only the caller's own
    assert (seen.scenario, seen.send_error) == (True, None)
    assert type(seen.errors["query other"]) is ConcurrentQueryError
    assert type(seen.errors["block other"]) is ConcurrentQueryError


@RECEIVER_TASKS
async def test_the_owner_nesting_under_a_leaked_open_block_reuses_its_own_pin(compile_env):
    # when: another task's leaked open block replaced the owner's entry; the owner nests first
    seen = await leaked_receiver_block_over_the_owner_s_entry(compile_env, nest_first=True)
    # then: its own pin (asked before the mapping), no re-pin error
    assert seen.entry_was_foreign is True
    assert (seen.nested_error, seen.nested_is_mine) == (None, True)


async def test_limit_a_context_pin_closed_elsewhere_during_the_send_is_dropped_by_the_merge(
    compile_env,
):
    # when: a sibling's pin of the caller's Context was open at the send and its block was exited
    # during the send in another Context (a finalizer)
    seen = await sibling_pin_closed_elsewhere_during_the_send(compile_env)
    # then: documented limit (ADR-0013 Decision 10) - the merge cannot tell it from a pin the
    # write-back revived and drops it: the caller's later query borrows
    assert (seen.z_open_before, seen.send_error) == (True, None)
    assert (seen.z_in_mapping, seen.other_pinned, seen.query_error) == (False, False, None)


@pytest.mark.parametrize("writer", WRITERS)
async def test_pinned_snapshot_repairs_every_dropped_pin_of_the_context(compile_env, writer):
    # when: a write-back dropped the caller's entries of two aliases; the caller takes the
    # snapshot itself (nothing looked either alias up first)
    seen = await pinned_snapshot_after_two_drops(compile_env, writer)
    # then: both are back in the mapping and in the snapshot
    assert seen.scenario is True
    assert (seen.in_mapping, seen.in_snapshot) == ((True, True), (True, True))


@pytest.mark.parametrize("writer", WRITERS)
async def test_a_send_s_receivers_see_both_of_a_sibling_s_dropped_pins(compile_env, writer):
    # when: a write-back dropped a sibling's entries of two aliases; a caller with no pin sends
    seen = await sibling_s_two_pins_dropped_before_the_send(compile_env, writer)
    # then: both repaired before the send (`run_core` repairs no sibling's pin itself)
    assert (seen.scenario, seen.send_error) == (True, None)
    assert type(seen.errors["query default"]) is ConcurrentQueryError
    assert type(seen.errors["query other"]) is ConcurrentQueryError
    assert type(seen.errors["block default"]) is ConcurrentQueryError
    assert type(seen.errors["block other"]) is ConcurrentQueryError

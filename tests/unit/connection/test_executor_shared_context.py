"""Two `pin()` blocks on two aliases in tasks that share ONE `Context` (Django's `_run_parallel`
runs the async receivers of one signal that way): each block's mapping entry is set from the
context's mapping at that moment, never from a copy read before the pool wait (review M1 of #22).
Code outside `pin()` that copies the shared Context and writes the copy back (a nested
`Signal.asend`, `sync_to_async`) must not take a sibling's open block away from it (review R1)."""

import pytest

from asyncopation import ConcurrentQueryError
from asyncopation.connection.executor import pin
from asyncopation.transaction import async_atomic
from tests.support.executors.context_writers import WRITERS
from tests.support.executors.shared_context import (
    both_entered_in_one_context,
    owner_block_while_a_sibling_writes_back,
    same_alias_in_one_context,
    stale_snapshot_in_one_context,
)


async def test_two_pins_in_one_shared_context_each_keep_their_own_executor(execenv):
    # when: both wait in the pool after reading the mapping, then both enter
    seen = await both_entered_in_one_context(execenv)
    # then: the second entry did not drop the first one
    assert seen["default"].same_after_peer_entered is True
    assert seen["other"].same_after_peer_entered is True


async def test_two_pins_in_one_shared_context_stay_pinned_once_both_entered(execenv):
    # when
    seen = await both_entered_in_one_context(execenv)
    # then: no block silently runs on a borrowed executor in autocommit
    assert (seen["default"].pinned_after_peer_entered, seen["other"].pinned_after_peer_entered) == (
        True,
        True,
    )


async def test_two_async_atomic_blocks_in_one_shared_context_stay_pinned(execenv):
    # when
    seen = await both_entered_in_one_context(execenv, async_atomic)
    # then
    assert seen["default"].same_after_peer_entered is True
    assert seen["other"].same_after_peer_entered is True


async def test_a_pin_left_while_a_peer_waits_in_the_pool_is_not_restored_by_the_peer(execenv):
    # when: the peer read the mapping while the `default` block was open
    after = await stale_snapshot_in_one_context(execenv)
    # then: the closed `default` pin is not in the shared context any more
    assert after.default_pinned is False


async def test_a_query_after_a_pin_left_while_a_peer_waited_runs_on_a_borrowed_executor(execenv):
    # when
    after = await stale_snapshot_in_one_context(execenv)
    # then: no ConcurrentQueryError from a resurrected, closed pin
    assert (after.query_error, after.rows) == (None, [(1,)])


async def test_an_async_atomic_block_left_while_a_peer_waits_is_not_restored(execenv):
    # when
    after = await stale_snapshot_in_one_context(execenv, async_atomic)
    # then
    assert (after.default_pinned, after.query_error) == (False, None)


@pytest.mark.parametrize("open_block", [pin, async_atomic], ids=["pin", "async_atomic"])
async def test_a_second_block_on_the_same_alias_in_one_shared_context_is_refused(
    execenv, open_block
):
    # when: two blocks on `default` both read the mapping before either got its connection
    outcome = await same_alias_in_one_context(execenv, open_block)
    # then: the second is refused as a block of another task would be (no silent overwrite)
    assert (type(outcome.first_error), type(outcome.second_error)) == (
        type(None),
        ConcurrentQueryError,
    )


@pytest.mark.parametrize("open_block", [pin, async_atomic], ids=["pin", "async_atomic"])
async def test_the_first_block_on_the_alias_stays_pinned_and_no_connection_leaks(
    execenv, open_block
):
    # when
    outcome = await same_alias_in_one_context(execenv, open_block)
    # then: the first block still runs in its own transaction; the refused block's connection
    # was back in the pool when the refusal reached it (not left to a finalizer), the first
    # block's once it ended; the in-flight units ended
    assert outcome.first_stays_pinned is True
    assert (outcome.released_at_refusal, outcome.released) == ([False, True], [True, True])
    assert outcome.registry_in_flight == 0


@pytest.mark.parametrize("open_block", [pin, async_atomic], ids=["pin", "async_atomic"])
@pytest.mark.parametrize("writer", WRITERS)
async def test_a_sibling_s_context_write_back_leaves_the_owner_its_pinned_executor(
    execenv, writer, open_block
):
    # when: the sibling's writer copied the shared context before the block was opened and
    # wrote the copy back while the block is open
    after = await owner_block_while_a_sibling_writes_back(execenv, writer, open_block)
    # then: the owner still gets its own pinned executor, not a borrowed one
    assert (after.writer_error, after.block_error) == (None, None)
    assert (after.pinned_at_entry, after.still_mine, after.pinned_now) == (True, True, True)


@pytest.mark.parametrize("open_block", [pin, async_atomic], ids=["pin", "async_atomic"])
@pytest.mark.parametrize("writer", WRITERS)
async def test_the_owner_s_statement_after_a_sibling_s_write_back_runs_on_its_pinned_connection(
    execenv, writer, open_block
):
    # when
    after = await owner_block_while_a_sibling_writes_back(execenv, writer, open_block)
    # then: no new connection, so the statement stays inside the block (its BEGIN / COMMIT)
    assert after.statement_borrowed is False
    assert execenv.other.borrows == 1

"""`SendSignal` with two async receivers that open `async_atomic` blocks (review M1 of #22).

Django's `Signal.asend` runs the async receivers of one send in `TaskGroup` children that share ONE
copy of the caller's context, and copies that context back into the caller's afterwards
(`_run_parallel`). A receiver's block on one alias must neither drop a sibling's block on another
alias nor leave a closed pin in the caller's context. A sibling receiver sees an open block of
another receiver on the same alias (one context): that limitation is documented in ADR-0013
Decision 10, not fixed."""

from asyncopation import ConcurrentQueryError
from tests.support.engine.signal_contexts import (
    receiver_block_left_while_a_sibling_waits,
    receivers_in_blocks_on_the_same_alias,
    receivers_in_blocks_on_two_aliases,
    sibling_queries_inside_a_receiver_s_block,
)


async def test_receivers_in_blocks_on_two_aliases_each_keep_their_own_pinned_executor(compile_env):
    # when: both receivers wait in the pool after reading the shared mapping, then both enter
    record = await receivers_in_blocks_on_two_aliases(compile_env)
    # then
    assert record.error is None
    assert record.same_after_peer_entered == {"default": True, "other": True}


async def test_receivers_in_blocks_on_two_aliases_never_run_their_block_in_autocommit(compile_env):
    # when
    record = await receivers_in_blocks_on_two_aliases(compile_env)
    # then: no block silently lost its pinned executor to the sibling's entry
    assert record.pinned_after_peer_entered == {"default": True, "other": True}


async def test_a_receiver_s_block_left_while_a_sibling_waits_does_not_reach_the_caller(compile_env):
    # when
    after = await receiver_block_left_while_a_sibling_waits(compile_env)
    # then: the closed pin of `default` was not copied back into the caller's context
    assert after.error is None
    assert after.default_pinned is False


async def test_the_caller_queries_its_alias_after_a_receiver_s_block_ended_while_a_sibling_waited(
    compile_env,
):
    # when
    after = await receiver_block_left_while_a_sibling_waits(compile_env)
    # then: no ConcurrentQueryError from a resurrected, closed pin
    assert (after.query_error, after.rows) == (None, [(1,)])


async def test_a_receiver_s_open_block_is_visible_to_its_sibling_receiver(compile_env):
    # when: the sibling queries `default` while the first receiver's block on it is open
    seen = await sibling_queries_inside_a_receiver_s_block(compile_env)
    # then: one shared context, so the sibling sees the block's pin and is refused
    # (documented limitation, ADR-0013 Decision 10)
    assert seen.sibling_saw_pinned is True
    assert type(seen.sibling_error) is ConcurrentQueryError
    assert seen.signal_error is None


async def test_two_receivers_opening_blocks_on_the_same_alias_refuse_the_second(compile_env):
    # when: both receivers waited in the pool before either set the shared mapping
    record = await receivers_in_blocks_on_the_same_alias(compile_env)
    # then: the second is refused (as a block of another task), the first was still pinned when
    # that happened, and the refused receiver gave its connection back
    assert type(record.error) is ConcurrentQueryError
    assert (record.first_stayed_pinned, record.in_flight) == (True, 0)

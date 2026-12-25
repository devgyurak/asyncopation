"""The connection of an `aiterator()` on a pool of one (ADR-0001 Decision 7): a query in its loop
waits for a second connection until the acquire timeout, a loop left without `aclosing` gives it back
through the event loop's finalizer, and an iteration that outlives a nested block goes on only when
its rows were fetched first."""

import pytest
from django.db import OperationalError

from tests.support.transaction.live_iterations import (
    left_without_aclosing,
    number_of_books,
    prefetch_without_a_second_connection,
    read_on_after_a_nested_block,
)


async def test_a_prefetch_that_gets_no_second_connection_ends_at_the_acquire_timeout(
    impatient_pool,
):
    # when
    outcome = await prefetch_without_a_second_connection()
    # then
    assert type(outcome.error) is OperationalError
    assert outcome.pool_after == outcome.pool_before


async def test_a_loop_left_without_aclosing_gives_its_connection_back(single_pool):
    # when
    outcome = await left_without_aclosing()
    # then
    assert outcome.loop_errors == []
    assert outcome.count > 2
    assert outcome.pool_after == outcome.pool_before


@pytest.mark.parametrize("rolled_back", [False, True], ids=["released", "rolled-back"])
async def test_a_stream_of_a_nested_block_ends_with_it(single_pool, rolled_back):
    # when
    outcome = await read_on_after_a_nested_block(rolled_back=rolled_back)
    # then: the rest of the chunk, then the error of a closed stream
    assert outcome == (2, "ConcurrentQueryError")


@pytest.mark.parametrize("rolled_back", [False, True], ids=["released", "rolled-back"])
async def test_an_iteration_with_a_prefetch_goes_on_in_the_outer_block(single_pool, rolled_back):
    # given
    books = await number_of_books()
    # when
    outcome = await read_on_after_a_nested_block("author", rolled_back=rolled_back)
    # then: every row was fetched in the nested block
    assert outcome == (books, "none")

"""``aiterator()`` over a recording driver: a stream read in chunks, never kept."""

import pytest

from tests.support.engine.iterating import (
    Ended,
    Iteration,
    cancel_while_reading,
    close_early,
    iterate_a_prefetched_queryset,
    iterate_an_evaluated_queryset,
    iterate_books,
    iterate_locked_books,
    modes_of_prefetched_books,
    refused_iteration,
)


async def test_the_instances_of_a_chunk_are_peers(compile_env):
    # when
    outcome = await iterate_books(compile_env)
    # then: a peers list per chunk, so it does not grow with the iteration
    assert outcome == Iteration([1, 2, 3], [2, 2, 1], {"FetchRaisePeers"}, ["stream"])


async def test_each_chunk_is_prefetched_while_the_stream_stays_open(compile_env):
    # when
    outcome = await iterate_books(compile_env, "author")
    # then
    assert outcome.pks == [1, 2, 3]
    assert outcome.kinds == ["stream", "fetch_all", "fetch_all"]


async def test_a_prefetch_on_a_pinned_connection_reads_every_row_first(compile_env):
    # when: the stream would keep the connection the prefetch needs
    outcome = await iterate_books(compile_env, "author", pinned=True)
    # then
    assert outcome.pks == [1, 2, 3]
    assert outcome.peers == [2, 2, 1]
    assert outcome.kinds == ["fetch_all", "fetch_all", "fetch_all"]


async def test_a_pinned_connection_streams_without_a_prefetch(compile_env):
    # when
    outcome = await iterate_books(compile_env, pinned=True)
    # then
    assert outcome.kinds == ["stream"]


@pytest.mark.parametrize(
    ("pinned", "outcome"),
    [(True, ([1, 2, 3], "none")), (False, ([], "TransactionManagementError"))],
    ids=["in-a-block", "outside"],
)
async def test_locked_rows_are_iterated_in_a_transaction_only(compile_env, pinned, outcome):
    # when
    locked = await iterate_locked_books(compile_env, pinned=pinned)
    # then
    assert locked == outcome


async def test_prefetched_objects_of_an_iteration_raise_on_an_implicit_query(
    compile_env, related_managers
):
    # when
    modes = await modes_of_prefetched_books(compile_env)
    # then: not the FETCH_ONE of the Prefetch's QuerySet
    assert modes == {"FetchRaisePeers"}


async def test_an_iteration_makes_no_thread_hop(compile_env, no_thread_hop):
    # when
    outcome = await iterate_books(compile_env, "author")
    # then
    assert outcome.pks == [1, 2, 3]


async def test_the_result_cache_is_neither_read_nor_filled(compile_env):
    # when
    outcome, cached = await iterate_an_evaluated_queryset(compile_env)
    # then: and the objects raise on access although the QuerySet was in FETCH_ONE
    assert outcome == Iteration([1, 2, 3], [3, 3, 3], {"FetchRaisePeers"}, ["stream"])
    assert cached == 1


async def test_a_queryset_whose_prefetch_already_ran_is_prefetched_again(compile_env):
    # when
    outcome, names = await iterate_a_prefetched_queryset(compile_env)
    # then: the objects are new ones
    assert outcome.kinds == ["stream", "fetch_all"]
    assert names == ["ann", "bob", "ann"]


@pytest.mark.parametrize(
    ("kind", "error", "message"),
    [
        ("zero", "ValueError", "Chunk size must be strictly positive."),
        ("negative", "ValueError", "Chunk size must be strictly positive."),
        ("own-iterable", "NotImplementedError", "OwnIterable"),
    ],
)
async def test_an_iteration_that_cannot_start_does_no_io(compile_env, kind, error, message):
    # when
    outcome = await refused_iteration(compile_env, kind)
    # then
    assert outcome[0] == error
    assert message in outcome[1]
    assert outcome[2] is False


async def test_closing_it_early_returns_the_connection(compile_env):
    # when
    ended = await close_early(compile_env)
    # then
    assert ended == Ended(streams_open=0, in_flight=0, cancelled=False)


async def test_a_cancellation_during_a_read_returns_the_connection(compile_env):
    # when
    ended = await cancel_while_reading(compile_env)
    # then
    assert ended == Ended(streams_open=0, in_flight=0, cancelled=True)

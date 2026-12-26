"""``alast``, ``aearliest``, ``alatest``, ``acontains``, ``aaggregate``, ``ain_bulk``, ``aexplain`` and
``aiterator`` match the sync ORM on every backend: values, types, order, errors and statements."""

import pytest

from tests.support.read_methods import (
    CALL_NAMES,
    IN_BULK_NAMES,
    ITERATION_NAMES,
    ITERATIONS_WITH_ROWS,
    book_counts,
    compared,
    counts_of_a_manager_with_its_own_count,
    explained,
    fetched_while_iterating,
    filled_cache_answers,
    in_bulk_by_a_deferred_key,
    in_bulk_by_a_relation,
    iterated,
    left_early,
    read_on_after_the_block,
    refreshed_through_a_version,
)


@pytest.mark.parametrize("name", CALL_NAMES)
async def test_a_read_method_answers_as_the_sync_orm(async_env, name):
    # when
    outcome = await compared(name)
    # then
    assert outcome.ours == outcome.django


@pytest.mark.parametrize("name", IN_BULK_NAMES)
async def test_an_in_bulk_case_finds_rows(async_env, name):
    # when
    outcome = await compared(name)
    # then: the comparison above is not vacuous
    assert outcome.django.value


@pytest.mark.parametrize(
    ("name", "django_statements"),
    [("defer", 3), ("only", 3), ("loaded-by-only", 1), ("loaded-by-defer", 1)],
)
async def test_in_bulk_loads_a_deferred_key_with_the_rows(async_env, name, django_statements):
    # when
    expected, ours, django_count, our_count = await in_bulk_by_a_deferred_key(name)
    # then: the same instances with the same fields loaded, without Django's query per instance
    assert len(expected) == 2
    assert ours == expected
    assert (django_count, our_count) == (django_statements, 1)


async def test_in_bulk_by_a_relation_needs_it_selected(async_env):
    # when
    keys, django_statements, blocked, statements = await in_bulk_by_a_relation()
    # then: Django loads the key of every object lazily
    assert (len(keys), django_statements) == (2, 3)
    assert (blocked, statements) == ("FieldFetchBlocked", 1)


async def test_in_bulk_by_a_selected_relation_is_django_s(async_env):
    # when
    keys, _, ours, statements = await in_bulk_by_a_relation("author")
    # then
    assert (ours, statements) == (keys, 1)


async def test_contains_reads_a_filled_cache_without_a_query(async_env):
    # when
    outcome = await filled_cache_answers()
    # then
    assert outcome == (True, False, 0)


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"format": "json"},
        {"format": "text"},
        {"format": "nonsense"},
        {"analyze": True},
        {"no such option": True},
        {"nonsense": True},
    ],
    ids=str,
)
async def test_explain_returns_the_plan_of_the_sync_orm(async_env, options):
    # when
    django, ours = await explained(options)
    # then: the same text but for its numbers (costs, measured times)
    assert ours == django


@pytest.mark.parametrize("in_block", [False, True], ids=["outside", "in-a-block"])
@pytest.mark.parametrize("chunk_size", [1, 4, 2000])
@pytest.mark.parametrize("name", ITERATION_NAMES)
async def test_aiterator_yields_the_rows_of_the_sync_iterator(
    async_env, name, chunk_size, in_block
):
    # when
    outcome = await iterated(name, chunk_size, in_block=in_block)
    # then: one statement for the rows, then the same prefetches for each chunk
    assert outcome.ours.value == outcome.django.value
    assert outcome.ours.statements == outcome.django.statements


@pytest.mark.parametrize("name", ITERATIONS_WITH_ROWS)
async def test_an_iteration_case_has_more_rows_than_a_chunk(async_env, name):
    # when
    outcome = await iterated(name, 1, in_block=False)
    # then
    assert len(outcome.django.value) > 1


@pytest.mark.parametrize("in_block", [False, True], ids=["outside", "in-a-block"])
async def test_an_aiterator_left_early_gives_its_connection_back(async_env, in_block):
    # given
    titles, count = await book_counts()
    # when
    closed = await left_early(in_block=in_block)
    # then
    assert closed.titles == titles[:3]
    assert (closed.count_after, closed.in_flight, closed.cache_filled) == (count, 0, False)


@pytest.mark.parametrize(
    ("lookups", "in_the_loop"),
    [
        pytest.param((), "ConcurrentQueryError", id="a-stream"),
        pytest.param(("author",), "none", id="with-a-prefetch"),
    ],
)
async def test_an_aiterator_of_a_block_cannot_be_read_on_after_it(async_env, lookups, in_the_loop):
    # when
    outcome = await read_on_after_the_block(*lookups)
    # then: the rows loaded in the block, then the error; a stream also refuses a query in its loop
    assert outcome == (2, in_the_loop, "ConcurrentQueryError")


@pytest.mark.parametrize("chunk_size", [1, 4, 2000])
async def test_afetch_in_the_loop_batches_as_fetch_peers_over_an_iterator(async_env, chunk_size):
    # when
    outcome = await fetched_while_iterating(chunk_size)
    # then: one author query per chunk that needs one
    assert outcome.ours.value == outcome.django.value
    assert outcome.ours.statements == outcome.django.statements


async def test_a_count_of_a_manager_class_is_left_out_as_django_s_acount_does(async_env):
    # when
    django, ours, books = await counts_of_a_manager_with_its_own_count()
    # then
    assert django == ours == books


async def test_a_refresh_reads_through_the_version_of_the_queryset(async_env):
    # when
    title, refreshed = await refreshed_through_a_version()
    # then
    assert refreshed == title

"""The single-level prefetch core (ADR-0010 Decisions 6 and 8) over recording drivers: requests,
assignment, cancellation, concurrent assignment, aliases and refusals (no database)."""

import pytest

from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation.engine.prefetch_level import prefetch_level_core
from asyncopation.engine.runner import Evaluate
from harness.catalog.models import Author
from tests.support.engine.scopeless import (
    REFUSAL_NAMES,
    GatheredPrefetches,
    LoadedModes,
    OneToOneState,
    PrefetchState,
    attribute_of,
    cache_authors,
    cached_relation,
    expected_refusal,
    prefetch_authors,
    prefetch_authors_queued,
    prefetch_cancelled_before_the_evaluation_ends,
    prefetch_failing,
    prefetch_on_another_alias,
    prefetch_profile_authors,
    prefetch_profiles,
    prefetch_profiles_while_another_task_assigns,
    prefetch_state,
    prefetch_while_another_task_assigns,
    prefetch_while_another_task_rekeys,
    prefetched_author_modes,
    prefetched_keys,
    refusal,
    request_types,
    requests_of,
    saved_author,
    saved_profile,
    three_books,
    two_gathered_prefetches,
)


def test_the_core_yields_one_evaluate_of_the_related_model_for_the_missing_keys():
    # given
    books = three_books()
    # when
    requests = requests_of(prefetch_level_core(books, "author"), [[]])
    # then
    assert request_types(requests) == [Evaluate]
    assert requests[0].queryset.model is Author
    assert prefetched_keys(requests[0].queryset) == [(10,), (11,)]


async def test_the_prefetch_fills_the_relation_cache_of_every_book(compile_env):
    # given
    books = three_books()
    # when
    outcome = await prefetch_authors(compile_env, books)
    # then
    assert prefetch_state(books) == PrefetchState(
        (10, 11, 10), (True, True, True), (True, True, True), True
    )
    assert attribute_of(outcome.result, "pk") == [10, 11]
    assert compile_env.default.kinds() == ["fetch_all"]


async def test_the_prefetch_skips_books_whose_author_is_already_cached(compile_env):
    # given
    books = three_books()
    books[1].author = Author(pk=11, name="cached")
    compile_env.default.queue([(10, "ann", "ann@example.com", None, None)])
    # when
    await prefetch_authors_queued(books)
    # then: one key asked for, the cached author kept
    assert prefetch_state(books).author_pks == (10, 11, 10)
    assert books[1].author.name == "cached"
    assert compile_env.default.statements[0].params == (10,)


async def test_a_prefetch_of_books_that_are_all_cached_runs_no_statement(compile_env):
    # given
    books = three_books()
    cache_authors(books, [Author(pk=10), Author(pk=11), None])
    # when
    outcome = await prefetch_authors_queued(books)
    # then
    assert outcome == []
    assert compile_env.default.statements == []


async def test_a_prefetch_of_no_instance_runs_no_statement(compile_env):
    # when
    outcome = await prefetch_authors_queued([])
    # then
    assert outcome == []
    assert compile_env.default.statements == []


async def test_a_book_whose_author_is_missing_caches_none(compile_env):
    # given: author 12 is not returned
    books = three_books()
    books[1].author_id = 12
    compile_env.default.queue([(10, "ann", "ann@example.com", None, None)])
    # when
    await prefetch_authors_queued(books)
    # then: cached as None, as Django's prefetch does for a dangling key
    assert prefetch_state(books).author_pks == (10, None, 10)
    assert prefetch_state(books).cached == (True, True, True)


async def test_a_cancellation_before_the_evaluation_ends_leaves_every_relation_cache_unchanged(
    compile_env,
):
    # given
    books = three_books()
    # when
    outcome = await prefetch_cancelled_before_the_evaluation_ends(compile_env, books)
    # then: Django's preparation loop already set the empty `_prefetched_objects_cache`
    assert outcome.cancelled is True
    assert prefetch_state(books) == PrefetchState(
        (None, None, None), (False, False, False), (True, True, True), False
    )


async def test_an_author_cached_with_the_same_key_during_the_await_is_kept(compile_env):
    # given
    books = three_books()
    # when
    assigned = await prefetch_while_another_task_assigns(compile_env, books)
    # then: book 3 got the row-loaded author 10, book 1 keeps the one assigned meanwhile
    assert books[0].author is assigned
    assert books[2].author is not assigned
    assert prefetch_state(books).author_pks == (10, 11, 10)


async def test_an_author_with_another_key_assigned_during_the_await_is_kept(compile_env):
    # given
    books = three_books()
    # when
    assigned = await prefetch_while_another_task_assigns(compile_env, books, pk=99)
    # then
    assert books[0].author is assigned
    assert prefetch_state(books).author_pks == (99, 11, 10)


async def test_the_evaluation_runs_on_the_alias_the_related_queryset_routes_to(compile_env):
    # when
    statements = await prefetch_on_another_alias(compile_env)
    # then: Django's router follows the instance hint (`_state.db`)
    assert statements == (0, 1)


@pytest.mark.parametrize("case", REFUSAL_NAMES)
async def test_an_unsupported_or_invalid_lookup_is_refused_before_any_statement(compile_env, case):
    # when
    outcome = await refusal(compile_env, case)
    # then
    assert outcome == expected_refusal(case)


async def test_a_book_whose_key_changed_during_the_await_is_left_uncached(compile_env):
    # given
    books = three_books()
    # when
    await prefetch_while_another_task_rekeys(compile_env, books)
    # then: the rows were fetched for author 10; author 12 is loaded by a later access
    assert books[0].author_id == 12
    assert prefetch_state(books).cached == (False, True, True)


async def test_a_failed_evaluation_leaves_every_relation_cache_unchanged(compile_env):
    # given
    books = three_books()
    # when
    outcome = await prefetch_failing(compile_env, books)
    # then
    assert outcome.error_type == "RuntimeError"
    assert prefetch_state(books) == PrefetchState(
        (None, None, None), (False, False, False), (True, True, True), False
    )


async def test_two_gathered_prefetches_of_the_same_books_keep_the_first_assignment(compile_env):
    # when
    outcome = await two_gathered_prefetches(compile_env, three_books())
    # then
    assert outcome == GatheredPrefetches(
        all_cached=True, from_first_finished=True, results_differ=True
    )


async def test_a_prefetch_of_items_that_are_no_model_instances_does_nothing(compile_env):
    # when
    outcome = await prefetch_authors_queued([1, 2])
    # then
    assert outcome == []
    assert compile_env.default.statements == []


async def test_a_reverse_one_to_one_prefetch_caches_each_profile_and_its_back_pointer(compile_env):
    # given
    authors = [saved_author(10), saved_author(11)]
    # when
    state = await prefetch_profiles(compile_env, authors)
    # then: author 11 has no profile and caches None; the loaded profile points back to its author
    assert state == OneToOneState(related_pks=(1, None), back_pointers=(True,))
    assert compile_env.default.kinds() == ["fetch_all"]


async def test_a_forward_one_to_one_prefetch_caches_each_author_and_its_back_pointer(compile_env):
    # given
    profiles = [saved_profile(1, 10), saved_profile(2, 11)]
    # when
    state = await prefetch_profile_authors(compile_env, profiles)
    # then
    assert state == OneToOneState(related_pks=(10, 11), back_pointers=(True, True))


async def test_the_loaded_objects_get_the_first_instance_s_mode_without_a_mode(compile_env):
    # when
    loaded = await prefetched_author_modes(compile_env, None)
    # then: Django's propagation (`get_queryset` copies the instance's FETCH_ONE)
    assert loaded == LoadedModes(modes=("FetchOne", "FetchOne"), shared_peers=False)


async def test_the_loaded_objects_get_the_mode_given_and_share_one_peers_list(compile_env):
    # when
    loaded = await prefetched_author_modes(compile_env, FETCH_RAISE_PEERS)
    # then
    assert loaded == LoadedModes(modes=("FetchRaisePeers", "FetchRaisePeers"), shared_peers=True)


async def test_a_profile_another_task_assigns_during_the_await_is_kept(compile_env):
    # given
    authors = [saved_author(10), saved_author(11)]
    # when
    assigned, loaded = await prefetch_profiles_while_another_task_assigns(compile_env, authors)
    # then: author 10 keeps the assigned profile; the loaded one only points back (harmless)
    assert cached_relation(authors[0], "profile") is assigned
    assert cached_relation(authors[1], "profile") is None
    assert cached_relation(loaded[0], "author") is authors[0]

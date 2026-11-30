"""The single-level prefetch core (ADR-0010 Decisions 6 and 8) over recording drivers: requests,
assignment, cancellation, concurrent assignment, aliases and refusals (no database)."""

import pytest

from asyncopation.engine.prefetch_level import prefetch_level_core
from asyncopation.engine.runner import Evaluate
from harness.catalog.models import Author
from tests.support.engine.scopeless import (
    REFUSALS,
    PrefetchState,
    attribute_of,
    cache_authors,
    prefetch_authors,
    prefetch_authors_queued,
    prefetch_cancelled_before_the_evaluation_ends,
    prefetch_on_another_alias,
    prefetch_state,
    prefetch_while_another_task_assigns,
    prefetched_keys,
    refusal,
    request_types,
    requests_of,
    three_books,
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
    await prefetch_authors_queued(compile_env, books)
    # then: one key asked for, the cached author kept
    assert prefetch_state(books).author_pks == (10, 11, 10)
    assert books[1].author.name == "cached"
    assert compile_env.default.statements[0].params == (10,)


async def test_a_prefetch_of_books_that_are_all_cached_runs_no_statement(compile_env):
    # given
    books = three_books()
    cache_authors(books, [Author(pk=10), Author(pk=11), None])
    # when
    outcome = await prefetch_authors_queued(compile_env, books)
    # then
    assert outcome == []
    assert compile_env.default.statements == []


async def test_a_prefetch_of_no_instance_runs_no_statement(compile_env):
    # when
    outcome = await prefetch_authors_queued(compile_env, [])
    # then
    assert outcome == []
    assert compile_env.default.statements == []


async def test_a_book_whose_author_is_missing_caches_none(compile_env):
    # given: author 12 is not returned
    books = three_books()
    books[1].author_id = 12
    compile_env.default.queue([(10, "ann", "ann@example.com", None, None)])
    # when
    await prefetch_authors_queued(compile_env, books)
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


async def test_an_author_assigned_by_another_task_during_the_await_is_kept(compile_env):
    # given
    books = three_books()
    # when
    assigned = await prefetch_while_another_task_assigns(compile_env, books)
    # then
    assert books[0].author is assigned
    assert prefetch_state(books).author_pks == (99, 11, 10)


async def test_the_evaluation_runs_on_the_alias_the_related_queryset_routes_to(compile_env):
    # when
    statements = await prefetch_on_another_alias(compile_env)
    # then: Django's router follows the instance hint (`_state.db`)
    assert statements == (0, 1)


@pytest.mark.parametrize(
    ("case", "error"),
    [
        ("forward-one-to-one", "NotImplementedError"),
        ("reverse-one-to-one", "NotImplementedError"),
        ("many-valued", "NotImplementedError"),
        ("nested-lookup", "NotImplementedError"),
        ("base-manager-with-prefetch-lookups", "NotImplementedError"),
        ("unknown-name", "AttributeError"),
        ("not-a-relation", "ValueError"),
    ],
)
async def test_an_unsupported_or_invalid_lookup_is_refused_before_any_statement(
    compile_env, case, error
):
    # when
    outcome = await refusal(compile_env, case)
    # then
    assert outcome == (error, 0)


def test_every_refusal_case_is_tested():
    # when
    cases = set(REFUSALS)
    # then
    assert cases == {
        "forward-one-to-one",
        "reverse-one-to-one",
        "many-valued",
        "nested-lookup",
        "base-manager-with-prefetch-lookups",
        "unknown-name",
        "not-a-relation",
    }

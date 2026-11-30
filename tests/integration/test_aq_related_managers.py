"""`aq(<related manager>)` matches the sync related manager (issue #18, ADR-0006 Decisions 1, 4).

Reverse FK, forward and reverse many-to-many, a composite-pk reverse FK, an empty manager and
generic relations on both models that have one, through every evaluator and filter chaining. A
generic relation looks its ContentType up when the descriptor builds the manager, so those tests
run with a ContentType cache filled by the sync ORM (`warm_content_types`) or, emptied first, by
`aprime_content_types` with the async side compared before any sync code runs (ADR-0012); the
cold-cache limits are pinned too.
`test_alist_differential.py` keeps the reverse-FK chains and many-to-many sticky filters of #6.
"""

import pytest
from django.db.models import Count
from hypothesis import given

from harness.catalog.models import Author, Book
from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.related_managers import (
    RelatedChainSpec,
    async_alist_error,
    chain_of,
    concurrent_primes,
    descriptor_errors_around_a_clear,
    first_key,
    prime_statements_against_sync,
    prime_sync_connection_attempts,
    primed_alist_differential,
    primed_cache_against_sync,
    primed_related_differential,
    related_chain_specs,
    related_differential,
    subject_owner,
    unsaved_owner,
)

pytestmark = XFAIL_UNTIL_ASYNCMY

SUBJECTS_WITH_ROWS = [
    "reverse-fk",
    "generic-author",
    "generic-book",
    "forward-m2m",
    "reverse-m2m",
    "composite-pk-reverse-fk",
]
OPS = ["alist", "aget", "afirst", "acount", "aexists"]


@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize("subject", SUBJECTS_WITH_ROWS)
async def test_aq_of_a_related_manager_reads_like_the_sync_manager(warm_content_types, subject, op):
    # given
    owner = await subject_owner(subject)
    key = await first_key(subject, owner)
    # when
    result = await related_differential(owner, subject, op, key=key)
    # then
    assert result.sync_outcome.error is None
    assert result.async_outcome == result.sync_outcome


@pytest.mark.parametrize("subject", SUBJECTS_WITH_ROWS)
async def test_aq_of_a_related_manager_returns_rows(warm_content_types, subject):
    # given
    owner = await subject_owner(subject)
    # when
    result = await related_differential(owner, subject, "alist")
    # then
    assert len(result.async_outcome.rows) > 0


@pytest.mark.parametrize("op", OPS)
async def test_aq_of_an_empty_related_manager_reads_like_the_sync_manager(async_env, op):
    # given: `aget` asks for pk None, which no row has
    owner = await subject_owner("empty")
    # when
    result = await related_differential(owner, "empty", op)
    # then
    assert result.async_outcome == result.sync_outcome


@pytest.mark.parametrize(
    ("subject", "chain"),
    [
        pytest.param(
            "generic-author", lambda m: m.filter(body__startswith="on "), id="generic-filter"
        ),
        pytest.param(
            "generic-book", lambda m: m.exclude(body="nope").order_by("-pk"), id="generic-exclude"
        ),
        pytest.param(
            "generic-author",
            lambda m: m.select_related("content_type").order_by("pk"),
            id="generic-select-related",
        ),
        pytest.param("generic-book", lambda m: m.values("body", "object_id"), id="generic-values"),
        pytest.param(
            "forward-m2m",
            lambda m: m.filter(name__startswith="tag-").order_by("-pk"),
            id="forward-m2m-filter",
        ),
        pytest.param(
            "reverse-m2m",
            lambda m: m.filter(pages__gte=0).select_related("author").order_by("pk"),
            id="reverse-m2m-filter-select-related",
        ),
        pytest.param(
            "composite-pk-reverse-fk",
            lambda m: m.filter(number__gte=1).order_by("-number"),
            id="composite-pk-filter",
        ),
        pytest.param(
            "composite-pk-reverse-fk",
            lambda m: m.values_list("isbn", flat=True),
            id="composite-pk-values-list",
        ),
    ],
)
@pytest.mark.parametrize("op", ["alist", "acount"])
async def test_aq_of_a_filtered_related_manager_reads_like_the_sync_manager(
    warm_content_types, subject, chain, op
):
    # given
    owner = await subject_owner(subject)
    # when
    result = await related_differential(owner, subject, op, chain=chain)
    # then
    assert result.sync_outcome.error is None
    assert result.async_outcome == result.sync_outcome


@pytest.mark.parametrize("subject", ["generic-author", "generic-book"])
async def test_aq_of_the_generic_relation_of_an_unsaved_instance_returns_no_rows_like_sync(
    warm_content_types, subject
):
    # given: unlike the other related managers, Django's generic one does not refuse an unsaved
    # instance; it queries `object_id IS NULL`
    owner = unsaved_owner(subject)
    # when
    result = await related_differential(owner, subject, "alist")
    # then
    assert result.sync_outcome.error is None
    assert result.sync_outcome.rows == ()
    assert result.async_outcome == result.sync_outcome


GENERIC_JOINS = [
    pytest.param(
        lambda: Author.objects.filter(comments__body="on author-1").order_by("pk"), id="filter"
    ),
    pytest.param(
        lambda: Author.objects.values("comments__body").order_by("pk", "comments__pk"),
        id="values",
    ),
    pytest.param(lambda: Author.objects.annotate(n=Count("comments")), id="annotate-count"),
]


@pytest.mark.parametrize("build", GENERIC_JOINS)
async def test_a_join_through_a_generic_relation_on_a_cold_content_type_cache_fails_to_compile(
    async_env, isolated_content_types, build
):
    # when: Django's `GenericRelation.get_extra_restriction` looks the ContentType up while the
    # SQL is generated, inside `compile_scope` (a documented limit, ADR-0012)
    error = await async_alist_error(build)
    # then
    assert error == "asyncopation.compile.wrapper.CompileOnlyConnectionError"


@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize("subject", ["generic-author", "generic-book"])
async def test_aq_of_a_generic_relation_after_priming_reads_like_the_sync_manager(
    async_env, isolated_content_types, subject, op
):
    # given: reading the owner fills the cache; the helper empties it, primes it and runs the
    # async side before any sync code
    owner = await subject_owner(subject)
    key = await first_key(subject, owner)
    # when
    result = await primed_related_differential(owner, subject, op, Author, Book, key=key)
    # then
    assert result.sync_outcome.error is None
    assert result.async_outcome == result.sync_outcome


@pytest.mark.parametrize("subject", ["generic-author", "generic-book"])
async def test_aq_of_a_generic_relation_after_priming_every_row_reads_like_sync(
    async_env, isolated_content_types, subject
):
    # given: the no-argument form loads every ContentType row of the alias
    owner = await subject_owner(subject)
    # when
    result = await primed_related_differential(owner, subject, "alist")
    # then
    assert len(result.async_outcome.rows) > 0
    assert result.async_outcome == result.sync_outcome


@pytest.mark.parametrize("build", GENERIC_JOINS)
async def test_a_join_through_a_generic_relation_compiles_after_priming_the_router_default(
    async_env, isolated_content_types, build
):
    # when: `using=None` primes the alias `GenericRelation.get_content_type` reads
    result = await primed_alist_differential(build, Author)
    # then
    assert result.sync_outcome.error is None
    assert len(result.sync_outcome.rows) > 0
    assert result.async_outcome == result.sync_outcome


@pytest.mark.parametrize("subject", ["generic-author", "generic-book"])
async def test_the_descriptor_works_after_priming_and_raises_once_the_cache_is_cleared(
    async_env, isolated_content_types, subject
):
    # given: `ContentType.objects.clear_cache()` (`flush`, `TransactionTestCase`) empties what the
    # helper filled (a documented limit, ADR-0012)
    owner = await subject_owner(subject)
    # when
    errors = await descriptor_errors_around_a_clear(owner, subject)
    # then
    assert errors == ("none", "django.core.exceptions.SynchronousOnlyOperation")


@pytest.mark.parametrize(
    ("subject", "chain"),
    [
        pytest.param(
            "generic-author", lambda m: m.filter(body__startswith="on "), id="generic-filter"
        ),
        pytest.param(
            "generic-book", lambda m: m.exclude(body="nope").order_by("-pk"), id="generic-exclude"
        ),
        pytest.param(
            "generic-author",
            lambda m: m.select_related("content_type").order_by("pk"),
            id="generic-select-related",
        ),
    ],
)
@pytest.mark.parametrize("op", ["alist", "acount"])
async def test_aq_of_a_filtered_generic_relation_after_priming_reads_like_the_sync_manager(
    async_env, isolated_content_types, subject, chain, op
):
    # given
    owner = await subject_owner(subject)
    # when
    result = await primed_related_differential(owner, subject, op, Author, Book, chain=chain)
    # then
    assert result.sync_outcome.error is None
    assert result.async_outcome == result.sync_outcome


@given(spec=related_chain_specs())
async def test_aq_of_random_related_manager_chains_matches_sync(
    warm_content_types, spec: RelatedChainSpec
):
    # given
    owner = await subject_owner(spec.subject)
    # when
    result = await related_differential(owner, spec.subject, "alist", chain=chain_of(spec))
    # then
    assert result.sync_outcome.error is None
    assert result.async_outcome == result.sync_outcome


async def test_priming_leaves_the_cache_the_sync_get_for_models_leaves(async_env):
    # when
    pair = await primed_cache_against_sync()
    # then: same pks, natural keys and ids, alias and Django's default fetch mode
    assert pair.async_ == pair.sync


async def test_priming_runs_as_many_statements_as_the_sync_get_for_models(async_env):
    # when
    counts = await prime_statements_against_sync()
    # then
    assert counts.sync == 1
    assert counts.async_ == counts.sync


async def test_priming_makes_no_sync_connection_attempt(async_env):
    # when
    attempts, keys = await prime_sync_connection_attempts()
    # then: and it did fill the cache
    assert attempts == 0
    assert {("catalog", "author"), ("catalog", "book")} <= keys


async def test_two_concurrent_primes_leave_the_cache_one_prime_leaves(async_env):
    # when
    primes = await concurrent_primes()
    # then
    assert primes.one["default"]
    assert primes.two_under_gather == primes.one

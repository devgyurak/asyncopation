"""Pins of the ContentType cache behaviour `aprime_content_types` relies on (ADR-0012, ledger
`ContentTypeManager._cache` / `_add_to_cache` / `_get_opts`). No database: a lookup that misses
the cache would query, which the unit tests refuse."""

import pytest

from tests.support.content_types import (
    GET_FOR_MODELS_AST_SHA256,
    cache_after_clear,
    db_manager_shares_the_cache,
    get_for_models_ast_sha256,
    lookup_after_add_to_cache,
    routed_join_lookup_hits,
)


@pytest.mark.parametrize("lookup", ["get_for_model", "get_for_models", "get_for_id"])
def test_a_row_added_to_the_cache_answers_the_manager_lookup_of_its_alias(lookup):
    # when
    answered = lookup_after_add_to_cache(lookup, "other", "other")
    # then
    assert answered


def test_the_generic_relation_descriptor_reads_the_cache_of_the_instance_alias():
    # when: the row is cached under "other" only and the instance was read from "other"
    answered = lookup_after_add_to_cache("descriptor", "other", "other")
    # then
    assert answered


def test_a_row_cached_under_another_alias_does_not_serve_the_descriptor():
    # when / then: the descriptor misses the cache and queries (a documented limit, ADR-0012)
    with pytest.raises(RuntimeError, match="Database access not allowed"):
        lookup_after_add_to_cache("descriptor", "other", "default")


def test_a_join_through_a_generic_relation_misses_a_row_cached_under_another_alias():
    # when / then: GenericRelation.get_content_type has no db_manager, so it reads the router's
    # default ("default"), not "other", and queries
    with pytest.raises(RuntimeError, match="Database access not allowed"):
        lookup_after_add_to_cache("generic-relation-join", "other", "ignored")


def test_a_join_through_a_generic_relation_reads_the_cache_of_the_router_default():
    # when: the alias argument is ignored; GenericRelation.get_content_type has no db_manager
    answered = lookup_after_add_to_cache("generic-relation-join", "default", "ignored")
    # then
    assert answered


def test_a_join_through_a_generic_relation_reads_the_cache_of_the_alias_the_router_picks():
    # when
    hit = routed_join_lookup_hits("other")
    # then: why `using=None` is the advice for joins (ADR-0012 Decision 2)
    assert hit


def test_clear_cache_empties_every_alias():
    # when
    cache = cache_after_clear()
    # then
    assert cache == {}


def test_db_manager_copies_share_one_cache():
    # when
    shared = db_manager_shares_the_cache()
    # then
    assert shared


def test_the_ported_get_for_models_is_unchanged_upstream():
    # when: a different digest means Django changed the function; re-read the port in
    # `_django.contenttypes.plan_natural_keys` (ledger `ported = true`), then update the digest
    digest = get_for_models_ast_sha256()
    # then
    assert digest == GET_FOR_MODELS_AST_SHA256

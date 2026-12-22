"""The halves of `last`, `earliest`, `latest`, `contains`, `aggregate`, `explain` and `in_bulk` that
run no query, on what the harness models have none of (no database)."""

import pytest

from tests.support.read_halves import (
    aggregate_of_a_distinct_on,
    contains_a_proxy,
    explain_option_with_a_comment,
    in_bulk_by_a_distinct_on,
    in_bulk_key,
    last_of_an_unordered_aggregation,
    last_ordering,
    latest_ordering,
    query_after,
    router_calls_of_in_bulk,
    shared_queryset_after,
    whole_in_bulk,
)


def test_last_of_an_unordered_queryset_is_the_last_by_pk():
    # when
    ordering = last_ordering()
    # then
    assert ordering == (("-pk",), True)


def test_last_after_an_aggregation_without_an_ordering_is_refused_as_in_django():
    # when
    django, ours = last_of_an_unordered_aggregation()
    # then
    assert django[0] == "TypeError"
    assert ours == django


def test_latest_takes_the_one_name_of_get_latest_by():
    # when
    ordering = latest_ordering()
    # then
    assert ordering == ("happened",)


@pytest.mark.parametrize("kind", ["last", "in-bulk", "in-bulk-of-everything"])
def test_a_read_never_changes_a_queryset_whose_methods_return_itself(kind):
    # when
    another, mode, shared_mode = shared_queryset_after(kind)
    # then
    assert another is True
    assert (mode, shared_mode) == ("FetchRaisePeers", "FetchOne")


def test_contains_takes_an_instance_of_a_proxy():
    # when
    queries = contains_a_proxy()
    # then
    assert queries is True


def test_an_aggregate_of_distinct_fields_is_refused_as_in_django():
    # when
    django, ours = aggregate_of_a_distinct_on()
    # then
    assert django[0] == "NotImplementedError"
    assert ours == django


@pytest.mark.parametrize("kind", ["aggregate", "explain"])
async def test_a_read_leaves_the_query_of_the_wrapper_as_it_was(compile_env, kind):
    # when
    before, after = await query_after(compile_env, kind)
    # then
    assert after == before == (("title",), True, [], None)


def test_an_explain_option_with_a_comment_is_refused_as_in_django():
    # when
    django, ours = explain_option_with_a_comment()
    # then
    assert django == ("ValueError", "Invalid option name: 'analyze--x'.")
    assert ours == django


@pytest.mark.parametrize(
    ("field_name", "outcome"),
    [
        pytest.param("code", "code__in", id="one-field-constraint"),
        pytest.param(
            "place",
            "in_bulk()'s field_name must be a unique field but 'place' isn't.",
            id="first-of-two-fields",
        ),
    ],
)
def test_in_bulk_takes_a_field_a_constraint_makes_unique(field_name, outcome):
    # when
    empty, ours = in_bulk_key(field_name)
    # then: an empty list answers before the check
    assert empty == ("none", "")
    assert ours == outcome


@pytest.mark.parametrize(("id_list", "calls"), [([1], 1), (None, 0)], ids=["ids", "everything"])
def test_in_bulk_asks_for_the_alias_only_with_an_id_list(id_list, calls):
    # when
    asked = router_calls_of_in_bulk(id_list)
    # then: as Django
    assert asked == calls


def test_in_bulk_takes_the_field_of_a_distinct_on():
    # when
    filter_key = in_bulk_by_a_distinct_on()
    # then
    assert filter_key == "place__in"


async def test_a_whole_in_bulk_leaves_the_queryset_unevaluated(compile_env):
    # when
    keys, cache_filled, modes = await whole_in_bulk(compile_env)
    # then
    assert keys == [1, 2, 3]
    assert cache_filled is False
    assert modes == {"FetchRaisePeers"}

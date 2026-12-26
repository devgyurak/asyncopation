"""Edges of the ``prefetch_related`` core no seeded QuerySet reaches (#17, no database)."""

from __future__ import annotations

import pytest

from tests.support.engine.prefetch_edges import (
    MixedLevel,
    below_an_already_prefetched_relation,
    deferred_author_ids_of,
    deferred_key_behind_an_own_attribute,
    descent_past_a_rekeyed_book,
    generic_relation_of_two_models_on_two_aliases,
    generic_targets_in_the_asked_mode,
    hinted_instance,
    labels_of_slots_with_one_filled,
    level_below_an_unnamed_reverse_many_to_many,
    lookup_of_a_property,
    lookups_run_before_the_back_pointers,
    many_to_many_by_release,
    many_to_many_on_a_deferred_key,
    many_to_many_rekeyed_while_its_alias_opens,
    many_valued_level,
    nested_prefetch_object_after_a_run,
    notes_with_text_object_ids,
    prefetch_done_after_alist,
    prefetch_done_of_a_related_queryset,
    refusal_of_an_object_without_a_key,
    reverse_relation_of_a_child_without_its_parent_pk,
    sliced_level_scopes,
    tags_of_two_books,
    to_attr_of_authors_with_one_filled,
    unnamed_reverse_many_to_many,
    unnamed_reverse_many_to_many_filled_during_the_key_load,
    unnamed_reverse_many_to_many_filled_while_its_alias_opens,
)
from tests.support.engine.prefetching import call_in_scope


async def test_a_successful_alist_marks_its_lookups_as_run(compile_env):
    # when
    done = await prefetch_done_after_alist(compile_env)
    # then: as Django's own evaluation, so a later sync use of the QuerySet runs none again
    assert done is True


async def test_a_prefetched_related_queryset_runs_no_lookup_again(compile_env, related_managers):
    # when
    done, statements = await prefetch_done_of_a_related_queryset(compile_env)
    # then
    assert (done, statements) == (True, 2)


async def test_a_back_lookup_of_a_prefetch_loads_the_object_as_in_django(
    compile_env, related_managers
):
    # when
    is_the_instance, emails = await lookups_run_before_the_back_pointers(compile_env)
    # then: a second, whole author, not the deferred instance the prefetch started from
    assert is_the_instance is False
    assert emails == ["ann@example.com"]


@pytest.mark.parametrize(
    ("meanwhile", "to_attr", "first"),
    [
        pytest.param("cached", None, "kept", id="cached"),
        pytest.param("to-attr", "shelf", "kept", id="to-attr-set"),
        pytest.param("rekeyed", None, "nothing", id="rekeyed"),
        pytest.param("rekeyed", "shelf", "nothing", id="rekeyed-to-attr"),
    ],
)
async def test_a_many_valued_level_leaves_an_instance_changed_in_flight(
    compile_env, related_managers, meanwhile, to_attr, first
):
    # when
    held, second_books = await many_valued_level(compile_env, meanwhile, to_attr)
    # then: ADR-0010 Decision 8
    assert (held, second_books) == (first, [2])


async def test_the_next_level_descends_to_what_the_instances_hold(compile_env):
    # when
    params, publisher = await descent_past_a_rekeyed_book(compile_env)
    # then: through the author another task cached; the re-keyed book has none and is not read
    assert params == [(10, 11), (5,)]
    assert publisher == 5


async def test_a_many_to_many_leaves_an_instance_rekeyed_while_its_alias_opens(
    compile_env, related_managers
):
    # when
    before_any_statement, first, second = await many_to_many_rekeyed_while_its_alias_opens(
        compile_env
    )
    # then: no empty list for a key the query never asked for
    assert before_any_statement is True
    assert (first, second) == ({}, [8])


@pytest.mark.parametrize("sliced", [False, True], ids=["whole", "sliced"])
async def test_a_many_to_many_prefetch_reads_the_connection_in_a_scope_only(compile_env, sliced):
    # when: outside a scope `connections[alias]` has no engine here
    tags = await tags_of_two_books(compile_env, sliced=sliced)
    # then
    assert tags == [[7], [8]]


async def test_a_lookup_that_ends_at_a_property_is_refused_as_in_django(compile_env):
    # when
    error, message = await lookup_of_a_property(compile_env)
    # then
    assert error == "ValueError"
    assert message.startswith("'pk' does not resolve to an item that supports prefetching")


async def test_a_nested_prefetch_object_is_not_changed_by_a_run(compile_env, related_managers):
    # when
    paths = await nested_prefetch_object_after_a_run(compile_env)
    # then: the caller can use it again
    assert paths == ("orders", "sales")


async def test_a_run_descends_through_the_lists_an_earlier_run_loaded(
    compile_env, related_managers
):
    # when
    params = await below_an_already_prefetched_relation(compile_env)
    # then: one query, for the books of both authors
    assert params == [(1, 3, 2)]


async def test_a_generic_relation_of_two_models_on_two_aliases_looks_each_type_up_first(
    compile_env, related_managers
):
    # when
    level = await generic_relation_of_two_models_on_two_aliases(compile_env)
    # then: two types and the comments on the first alias, the book's type on its own
    assert level == MixedLevel([1], [2], 3, 1)


@pytest.mark.parametrize(
    ("kind", "queries"),
    [
        pytest.param("aliases", [("Book", "default"), ("Book", "other")], id="aliases"),
        pytest.param("models", [("Book", "default"), ("AuthorProfile", "default")], id="models"),
    ],
)
def test_deferred_keys_are_loaded_per_model_and_alias(kind, queries):
    # when
    loaded, author_ids = deferred_author_ids_of(kind)
    # then: the second one never gets the row of the first query that has its pk
    assert (loaded, author_ids) == (queries, [10, 11])


async def test_a_deferred_many_to_many_key_is_loaded_before_the_manager_reads_it(
    compile_env, related_managers
):
    # when
    params, labels = await many_to_many_on_a_deferred_key(compile_env)
    # then: one key query for both slots
    assert params == [(1, 2), ("a", "b")]
    assert labels == [[5], [6]]


async def test_the_deferred_key_of_an_instance_with_its_to_attr_set_is_not_loaded(
    compile_env, related_managers
):
    # when
    params = await to_attr_of_authors_with_one_filled(compile_env)
    # then
    assert params == [(1,), ("a",)]


async def test_the_deferred_key_of_an_instance_with_the_relation_cached_is_not_loaded(
    compile_env, related_managers
):
    # when
    params = await labels_of_slots_with_one_filled(compile_env)
    # then
    assert params == [(1,), ("a",)]


@pytest.mark.parametrize(
    ("when", "first"), [("meanwhile", [9]), ("before", [5])], ids=["meanwhile", "before"]
)
async def test_a_reverse_many_to_many_without_a_related_name_filled_in_flight_is_kept(
    compile_env, related_managers, when, first
):
    # when
    crates = await unnamed_reverse_many_to_many(compile_env, when)
    # then: a sibling task's rows stay; a relation filled before is prefetched again, as in Django
    assert crates == (first, [6])


async def test_the_level_below_an_unnamed_relation_descends_to_what_a_sibling_task_filled(
    compile_env, related_managers
):
    # when
    params, codes = await level_below_an_unnamed_reverse_many_to_many(compile_env)
    # then: the slots of the crates the labels hold, not of the dropped crate 5; the crates cached
    # before the prefetch were fetched again, as in Django
    assert params == [(1, 2), (3, 4)]
    assert codes == ["c", "d"]


async def test_an_unnamed_relation_filled_while_a_deferred_key_loads_is_kept(
    compile_env, related_managers
):
    # when
    still_deferred, bins = await unnamed_reverse_many_to_many_filled_during_the_key_load(
        compile_env
    )
    # then
    assert (still_deferred, bins) == (True, [9])


async def test_an_unnamed_relation_filled_while_its_alias_opens_is_kept(
    compile_env, related_managers
):
    # when
    before_any_statement, crates = await unnamed_reverse_many_to_many_filled_while_its_alias_opens(
        compile_env
    )
    # then
    assert (before_any_statement, crates) == (True, [9])


async def test_a_deferred_parent_pk_is_answered_by_the_child_s_link(compile_env, related_managers):
    # when
    params, parts = await reverse_relation_of_a_child_without_its_parent_pk(compile_env)
    # then: no key query
    assert (params, parts) == ([(3,)], [8])


async def test_a_deferred_key_behind_an_own_descriptor_is_refused(compile_env, monkeypatch):
    # when
    error, message, statements = await deferred_key_behind_an_own_attribute(
        compile_env, monkeypatch
    )
    # then
    assert (error, statements) == ("NotImplementedError", 0)
    assert "'vehicle_id', whose class attribute (OwnAttribute)" in message


@pytest.mark.parametrize(
    ("using", "alias"), [(None, "default"), ("other", "other")], ids=["default", "using"]
)
def test_a_sliced_prefetch_is_filtered_with_the_connection_of_its_queryset(
    using, alias, related_managers
):
    # when
    scopes = sliced_level_scopes(using)
    # then
    assert scopes == [alias]


@pytest.mark.parametrize("kind", ["own", "given"])
def test_a_many_valued_level_hints_its_first_instance_to_the_router(kind, related_managers):
    # when
    hinted = hinted_instance(kind)
    # then
    assert hinted == (True, "Book")


async def test_generic_targets_get_the_mode_the_caller_asks_for(compile_env):
    # when
    mode = await generic_targets_in_the_asked_mode(compile_env)
    # then: not the comment's own FETCH_ONE
    assert mode == "FetchRaisePeers"


async def test_a_generic_relation_converts_text_object_ids_to_the_pk_s_type(
    compile_env, related_managers
):
    # when
    notes = await notes_with_text_object_ids(compile_env)
    # then
    assert notes == [[2], [1, 3]]


async def test_a_call_in_scope_outside_a_block_sees_autocommit(compile_env):
    # when
    call = await call_in_scope(compile_env, lambda wrapper: wrapper.get_autocommit())
    # then
    assert call.answer is True


@pytest.mark.parametrize("after_6_1", [False, True], ids=["6.1", "after-6.1"])
async def test_a_many_to_many_prefetch_finds_its_rows_with_the_branch_of_each_release(
    compile_env, after_6_1
):
    # when
    tags = await many_to_many_by_release(compile_env, after_6_1=after_6_1)
    # then
    assert tags == [[7], [8]]


@pytest.mark.parametrize(
    ("after_6_1", "what"),
    [(False, "unsaved objects"), (True, "objects without a primary key")],
    ids=["6.1", "after-6.1"],
)
def test_contains_refuses_an_object_without_a_key_in_the_words_of_the_release(after_6_1, what):
    # when
    message = refusal_of_an_object_without_a_key(after_6_1=after_6_1)
    # then
    assert message == f"QuerySet.contains() cannot be used on {what}."

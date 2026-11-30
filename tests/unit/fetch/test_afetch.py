"""`afetch()` over recording drivers (ADR-0010 Decisions 2, 3 and 8; no database): the dispatch over
the live peers, the paths answered without a statement, the errors raised before any, cancellation,
values another task assigns and keys it changes during the await, and `AsyncFetch`."""

import pickle

import pytest
from django.db.models import FETCH_ONE, FETCH_PEERS, FETCH_RAISE  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation import AFETCH_ONE, AFETCH_PEERS, AsyncFetch, afetch
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from harness.catalog.models import Author, Book
from tests.support.afetch_unit import (
    AUTHOR_ROWS,
    ERROR_NAMES,
    OVERRIDE_NAMES,
    PLACE_ROW,
    PROFILE_ROW,
    SCOPES,
    WRITER_ROW,
    CoreEnd,
    Essay,
    Gathered,
    Note,
    authors,
    books,
    both_one_path_assignments,
    cached,
    cached_pks,
    cancelled_run,
    deferring,
    drafts,
    error_case,
    essays,
    expected_error,
    fetch_one_core_after_a_miss,
    is_proxy_writer_does_not_exist,
    loaded,
    locked_shops,
    modes_and_peers,
    outside_its_own_peers,
    override_case,
    parent_built_from,
    prepared,
    profiles,
    restaurants,
    rows_for,
    run,
    run_a_materialization_error_while_another_task_rekeys,
    run_a_missing_reverse_row_with_an_overridden_is_cached,
    run_a_missing_row_through_a_proxy_queryset,
    run_a_missing_row_with_an_overridden_is_cached,
    run_on,
    run_while_another_task_assigns,
    run_while_another_task_assigns_a_profile,
    run_while_another_task_caches_another_key,
    run_while_another_task_caches_none,
    run_while_another_task_caches_the_same_key,
    run_while_another_task_changes_the_pk,
    run_while_another_task_rekeys,
    run_while_another_task_sets_none,
    saved,
    share_one_peers_list,
    skip_every_assignment,
    sql_of,
    two_gathered_afetches,
    without,
)
from tests.support.engine.scopeless import OTHER

# -- dispatch ---------------------------------------------------------------------------------


async def test_afetch_peers_loads_every_missing_peer_in_one_statement(compile_env):
    # given
    peers = books(10, 11, 10)
    # when
    outcome = await run(compile_env, peers[0], "author", [AUTHOR_ROWS[10], AUTHOR_ROWS[11]])
    # then
    assert outcome.value_pk == 10
    assert cached_pks(peers, "author") == (10, 11, 10)
    assert outcome.params == [(10, 11)]


async def test_afetch_one_loads_the_instance_only(compile_env):
    # given
    peers = books(10, 11)
    # when
    outcome = await run(compile_env, peers[1], "author", [AUTHOR_ROWS[11]], mode=AFETCH_ONE)
    # then: `get()` of author 11, limited as Django's `get()` is
    assert cached_pks(peers, "author") == ("<missing>", 11)
    assert outcome.params == [(11,)]
    assert "LIMIT 21" in sql_of(outcome)


async def test_an_instance_without_live_peers_takes_the_one_path_under_afetch_peers(compile_env):
    # given: an unpickled instance has no peers list (its original's peers stay alive)
    originals = books(10, 11)
    book = pickle.loads(pickle.dumps(originals[0]))
    # when
    outcome = await run(compile_env, book, "author", [AUTHOR_ROWS[10]])
    # then: `get()`, not the prefetch of both authors
    assert outcome.params == [(10,)]
    assert "LIMIT 21" in sql_of(outcome)


async def test_dead_peers_are_left_out_of_the_many_path(compile_env):
    # given: the second of three peers was collected
    peers = without(books(10, 11, 12), 1)
    # when
    outcome = await run(compile_env, peers[0], "author", [AUTHOR_ROWS[10], AUTHOR_ROWS[12]])
    # then
    assert outcome.params == [(10, 12)]
    assert "LIMIT" not in sql_of(outcome)


async def test_an_instance_whose_only_other_peer_was_collected_takes_the_one_path(compile_env):
    # given
    peers = without(books(10, 11), 1)
    # when
    outcome = await run(compile_env, peers[0], "author", [AUTHOR_ROWS[10]])
    # then
    assert "LIMIT 21" in sql_of(outcome)


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_the_statement_runs_on_the_alias_the_instance_was_loaded_from(compile_env, mode):
    # given
    peers = books(10, 11, alias=OTHER)
    # when
    outcome = await run_on(
        compile_env.other, compile_env, peers[0], "author", rows_for(peers, mode), mode=mode
    )
    # then: Django's router follows the instance hint (`_state.db`)
    assert outcome.value_pk == 10
    assert (len(compile_env.default.statements), len(compile_env.other.statements)) == (0, 1)


async def test_peers_whose_relation_is_cached_are_not_asked_for(compile_env):
    # given
    peers = books(10, 11, 12)
    peers[1].author = Author(pk=11, name="cached")
    # when
    outcome = await run(compile_env, peers[0], "author", [AUTHOR_ROWS[10], AUTHOR_ROWS[12]])
    # then
    assert outcome.params == [(10, 12)]
    assert cached(peers[1], "author").name == "cached"


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        pytest.param(AFETCH_PEERS, (("FetchRaisePeers", 2), ("FetchRaisePeers", 2)), id="peers"),
        pytest.param(AFETCH_ONE, (("FetchRaisePeers", 1),), id="one"),
    ],
)
async def test_every_object_afetch_loads_raises_on_access_and_has_its_query_s_peers(
    compile_env, mode, expected
):
    # given: parents in FETCH_ONE, whose mode Django would give the loaded objects (Decision 3)
    peers = books(10, 11, mode=FETCH_ONE)
    # when
    await run(compile_env, peers[0], "author", rows_for(peers, mode), mode=mode)
    # then
    assert modes_and_peers(loaded(peers, "author")) == expected


async def test_the_objects_of_one_many_path_query_share_one_peers_list(compile_env):
    # given
    peers = books(10, 11)
    # when
    await run(compile_env, peers[0], "author", [AUTHOR_ROWS[10], AUTHOR_ROWS[11]])
    # then
    assert share_one_peers_list([cached(peers[0], "author"), cached(peers[1], "author")])


# -- no statement -----------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_a_cached_relation_is_returned_without_a_statement(compile_env, mode):
    # given
    book = books(10)[0]
    book.author = Author(pk=10, name="loaded")
    # when
    outcome = await run(compile_env, book, "author", mode=mode)
    # then
    assert outcome.value.name == "loaded"
    assert outcome.statements == []


async def test_a_null_nullable_key_is_none_without_a_statement(compile_env):
    # given
    author = saved(Author(pk=10, publisher_id=None))
    # when
    outcome = await run(compile_env, author, "publisher")
    # then
    assert (outcome.value, outcome.statements) == (None, [])
    assert cached(author, "publisher") is None


async def test_a_null_non_null_key_raises_related_object_does_not_exist_without_a_statement(
    compile_env,
):
    # given
    book = saved(Book(pk=1, author_id=None))
    # when
    outcome = await run(compile_env, book, "author")
    # then
    assert (outcome.error_type, outcome.message) == (
        "RelatedObjectDoesNotExist",
        "Book has no author.",
    )
    assert isinstance(outcome.error, Author.DoesNotExist)
    assert outcome.statements == []


async def test_an_unsaved_parent_has_no_reverse_one_to_one_without_a_statement(compile_env):
    # given
    author = Author(name="new")
    # when
    outcome = await run(compile_env, author, "profile")
    # then
    assert (outcome.error_type, outcome.message) == (
        "RelatedObjectDoesNotExist",
        "Author has no profile.",
    )
    assert outcome.statements == []


async def test_afetch_one_builds_an_mti_parent_from_the_child_s_columns_without_a_statement(
    compile_env,
):
    # given
    children = restaurants(6, 7)
    # when
    outcome = await run(compile_env, children[0], "place_ptr", mode=AFETCH_ONE)
    # then: the parent raises on access and has no peers (Decision 3), its child is cached on it
    assert (outcome.value_pk, outcome.statements) == (6, [])
    assert modes_and_peers([outcome.value]) == (("FetchRaisePeers", 0),)
    assert cached(outcome.value, "restaurant") is children[0]


async def test_afetch_peers_of_an_mti_parent_link_loads_the_parents_of_the_peers(compile_env):
    # given
    children = restaurants(6, 7)
    # when
    outcome = await run(compile_env, children[0], "place_ptr", [PLACE_ROW, (7, "place-7", None)])
    # then: Django's many-path queries
    assert outcome.params == [(6, 7)]
    assert cached_pks(children, "place_ptr") == (6, 7)


async def test_an_mti_parent_with_a_deferred_field_is_queried_on_the_one_path(compile_env):
    # given
    children = restaurants(6, 7, deferred_name=True)
    # when
    outcome = await run(compile_env, children[0], "place_ptr", [PLACE_ROW], mode=AFETCH_ONE)
    # then
    assert outcome.params == [(6,)]


async def test_the_parent_built_from_its_child_takes_the_one_path(compile_env):
    # given: a parent built from its child's columns has no peers (the children own 10 and 11)
    children = restaurants(6, 7, owners=(10, 11))
    await afetch(children[0], "place_ptr", mode=AFETCH_ONE)
    parent = parent_built_from(children[0])
    # when
    outcome = await run(compile_env, parent, "owner", [AUTHOR_ROWS[10]])
    # then
    assert outcome.params == [(10,)]
    assert "LIMIT 21" in sql_of(outcome)


async def test_a_value_cached_on_an_mti_ancestor_is_returned_without_a_statement(compile_env):
    # given: the inherited `owner` is cached on the restaurant's cached parent
    child = restaurants(6)[0]
    await afetch(child, "place_ptr", mode=AFETCH_ONE)
    parent_built_from(child).owner = Author(pk=10, name="owner")
    # when
    outcome = await run(compile_env, child, "owner")
    # then
    assert (outcome.value.name, outcome.statements) == ("owner", [])


# -- one-to-ones ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        pytest.param(AFETCH_PEERS, (1, None), id="peers"),
        pytest.param(AFETCH_ONE, (1, "<missing>"), id="one"),
    ],
)
async def test_a_reverse_one_to_one_is_loaded_with_its_back_pointer(compile_env, mode, expected):
    # given: author 11 has no profile
    parents = authors(10, 11)
    # when
    outcome = await run(compile_env, parents[0], "profile", [PROFILE_ROW], mode=mode)
    # then: under AFETCH_PEERS the other author caches None
    assert outcome.value_pk == 1
    assert cached(outcome.value, "author") is parents[0]
    assert cached_pks(parents, "profile") == expected


async def test_a_missing_reverse_one_to_one_raises_and_is_cached_as_none(compile_env):
    # given
    parents = authors(11)
    # when
    outcome = await run(compile_env, parents[0], "profile", [], mode=AFETCH_ONE)
    # then
    assert (outcome.error_type, outcome.message) == (
        "RelatedObjectDoesNotExist",
        "Author has no profile.",
    )
    assert cached(parents[0], "profile") is None


async def test_a_forward_one_to_one_caches_the_instance_on_the_loaded_object(compile_env):
    # given
    children = profiles(10, 11)
    # when
    outcome = await run(compile_env, children[0], "author", [AUTHOR_ROWS[10]], mode=AFETCH_ONE)
    # then
    assert cached(outcome.value, "profile") is children[0]


# -- errors before any statement --------------------------------------------------------------


@pytest.mark.parametrize("name", ERROR_NAMES)
async def test_an_attribute_afetch_cannot_load_is_refused_before_any_statement(compile_env, name):
    # given
    instance, attribute = error_case(name)
    # when
    outcome = await run(compile_env, instance, attribute)
    # then
    error, fragment = expected_error(name)
    assert outcome.error_type == error
    assert fragment in outcome.message
    assert outcome.statements == []


async def test_an_unknown_name_raises_attribute_error_naming_the_attribute(compile_env):
    # when
    outcome = await run(compile_env, books(10)[0], "nothing")
    # then: as `getattr` raises it
    assert outcome.attribute_error == ("nothing", 1)


@pytest.mark.parametrize(
    "mode", ["AFETCH_PEERS", None, 1, FETCH_PEERS, FETCH_ONE, FETCH_RAISE, FETCH_RAISE_PEERS]
)
async def test_a_mode_that_is_no_afetch_mode_raises_type_error_before_any_statement(
    compile_env, mode
):
    # when
    outcome = await run(compile_env, books(10)[0], "author", mode=mode)
    # then
    assert outcome.error_type == "TypeError"
    assert "AFETCH_ONE or AFETCH_PEERS" in outcome.message
    assert outcome.statements == []


async def test_an_unknown_name_is_reported_before_a_bad_mode(compile_env):
    # when
    outcome = await run(compile_env, books(10)[0], "nothing", mode="bad")
    # then: the name is resolved first
    assert outcome.error_type == "AttributeError"
    assert outcome.statements == []


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_a_deferred_key_of_the_instance_is_refused_before_any_statement(compile_env, mode):
    # given
    peers = deferring(books(10, 11), "author_id", 0)
    # when
    outcome = await run(compile_env, peers[0], "author", mode=mode)
    # then
    assert outcome.error_type == "NotImplementedError"
    assert "issue #15" in outcome.message
    assert outcome.statements == []


async def test_a_deferred_key_of_a_missing_peer_is_refused_before_the_prefetch_prepares_any(
    compile_env,
):
    # given
    peers = deferring(books(10, 11, 12), "author_id", 2)
    # when
    outcome = await run(compile_env, peers[0], "author")
    # then
    assert outcome.error_type == "NotImplementedError"
    assert prepared(peers) == (False, False, False)
    assert outcome.statements == []


# -- dangling keys: fetch_one and fetch_many differ (ADR-0010 Context) ------------------------


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_a_dangling_key_raises_does_not_exist_on_the_one_path(compile_env, mode):
    # given: AFETCH_PEERS with no other live peer takes the one-path too
    book = books(99)[0]
    # when
    outcome = await run(compile_env, book, "author", [], mode=mode)
    # then: nothing cached
    assert (outcome.error_type, outcome.message) == (
        "DoesNotExist",
        "Author matching query does not exist.",
    )
    assert cached(book, "author") == "<missing>"
    assert len(outcome.statements) == 1


# -- cancellation and other tasks -------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "prepared_peers"),
    [
        # Django's prefetch sets the empty `_prefetched_objects_cache` before its query (Decision 8)
        pytest.param(AFETCH_PEERS, (True, True), id="peers"),
        pytest.param(AFETCH_ONE, (False, False), id="one"),
    ],
)
async def test_a_cancelled_afetch_leaves_every_relation_cache_unchanged(
    compile_env, mode, prepared_peers
):
    # given
    peers = books(10, 11)
    # when
    outcome = await cancelled_run(compile_env, peers[0], "author", mode)
    # then
    assert outcome.cancelled is True
    assert cached_pks(peers, "author") == ("<missing>", "<missing>")
    assert prepared(peers) == prepared_peers


@pytest.mark.parametrize(
    ("mode", "prepared_parents"),
    [
        pytest.param(AFETCH_PEERS, (True, True), id="peers"),
        pytest.param(AFETCH_ONE, (False, False), id="one"),
    ],
)
async def test_a_cancelled_reverse_one_to_one_afetch_leaves_every_cache_unchanged(
    compile_env, mode, prepared_parents
):
    # given
    parents = authors(10, 11)
    # when
    outcome = await cancelled_run(compile_env, parents[0], "profile", mode)
    # then
    assert outcome.cancelled is True
    assert cached_pks(parents, "profile") == ("<missing>", "<missing>")
    assert prepared(parents) == prepared_parents


@pytest.mark.parametrize(
    ("mode", "other_peer"),
    [
        pytest.param(AFETCH_PEERS, 11, id="peers"),
        pytest.param(AFETCH_ONE, "<missing>", id="one"),
    ],
)
async def test_a_value_another_task_assigns_during_the_await_is_kept_and_returned(
    compile_env, mode, other_peer
):
    # given
    peers = books(10, 11)
    # when
    outcome, assigned = await run_while_another_task_assigns(compile_env, peers, mode)
    # then: the other book still got its author under AFETCH_PEERS
    assert outcome.value is assigned
    assert cached(peers[0], "author") is assigned
    assert cached_pks(peers[1:], "author") == (other_peer,)


@pytest.mark.parametrize(
    ("mode", "path_marker"),
    [
        pytest.param(AFETCH_PEERS, " IN (", id="peers"),
        pytest.param(AFETCH_ONE, "LIMIT 21", id="one"),
    ],
)
async def test_an_instance_re_keyed_during_the_await_is_loaded_again_in_the_same_mode(
    compile_env, mode, path_marker
):
    # given
    peers = books(10, 11)
    rows = [rows_for(peers, mode), [AUTHOR_ROWS[12]]]
    # when
    outcome = await run_while_another_task_rekeys(compile_env, peers[0], [12], rows, mode)
    # then: the second load asks for the current key, on the call's path (the prefetch of the
    # missing peer, or `get()`)
    assert outcome.value_pk == 12
    assert outcome.params[1] == (12,)
    assert path_marker in sql_of(outcome, 1)


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_a_none_another_task_assigns_to_a_non_null_relation_during_the_await_raises(
    compile_env, mode
):
    # given
    peers = books(10, 11)
    # when: `book.author = None` sets the key to None and caches None
    outcome = await run_while_another_task_sets_none(compile_env, peers, mode)
    # then: what `book.author` raises now, on Django 6.1.3 as on 6.1.4
    assert (outcome.error_type, outcome.message) == (
        "RelatedObjectDoesNotExist",
        "Book has no author.",
    )
    assert len(outcome.statements) == 1


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_a_profile_another_task_assigns_during_the_await_is_kept_and_returned(
    compile_env, mode
):
    # given
    parents = authors(10, 11)
    # when
    outcome, assigned = await run_while_another_task_assigns_a_profile(compile_env, parents, mode)
    # then
    assert outcome.value is assigned
    assert cached(parents[0], "profile") is assigned


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_a_parent_whose_pk_changed_during_the_await_is_loaded_again(compile_env, mode):
    # given
    parents = authors(10, 11)
    # when
    outcome = await run_while_another_task_changes_the_pk(compile_env, parents, mode)
    # then: the profile of the current pk, asked for by that pk
    assert outcome.value_pk == 2
    assert len(outcome.statements) == 2
    assert outcome.params[1] == (12,)


async def test_an_instance_re_keyed_twice_is_loaded_three_times(compile_env):
    # given
    peers = books(10, 11)
    rows = [[AUTHOR_ROWS[10], AUTHOR_ROWS[11]], [AUTHOR_ROWS[12]], [AUTHOR_ROWS[11]]]
    # when
    outcome = await run_while_another_task_rekeys(
        compile_env, peers[0], [12, 11], rows, AFETCH_PEERS
    )
    # then
    assert outcome.value_pk == 11
    assert len(outcome.statements) == 3


async def test_an_instance_missing_from_its_own_peers_raises_key_error_without_looping(
    compile_env,
):
    # given: the instance's peers list holds only the other two
    peers = books(10, 11, 12)
    instance = outside_its_own_peers(peers)
    # when
    outcome = await run(compile_env, instance, "author", [AUTHOR_ROWS[11], AUTHOR_ROWS[12]])
    # then: as Django's `get_cached_value` after `fetch()`
    assert outcome.error_type == "KeyError"
    assert len(outcome.statements) == 1


async def test_two_gathered_afetches_of_peers_return_the_cached_objects(compile_env):
    # when
    gathered = await two_gathered_afetches(compile_env)
    # then: the second assignment keeps what the first cached
    assert gathered == Gathered(same_object=True, statements=2)


# -- where the synchronous stretches run, AsyncFetch ------------------------------------------


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_the_base_manager_builds_its_queryset_outside_compile_scope(compile_env, mode):
    # given
    SCOPES.clear()
    peers = essays(7, 8)
    # when
    await run(compile_env, peers[0], "writer", [WRITER_ROW], mode=mode)
    # then
    assert SCOPES == [False]


async def test_a_declared_async_fetch_loads_through_the_bound_call(compile_env):
    # given
    essay = essays(7)[0]
    compile_env.default.queue([WRITER_ROW])
    # when
    writer = await essay.afetch("writer", mode=AFETCH_ONE)
    # then
    assert writer.pk == 7
    assert cached(essay, "writer") is writer


def test_async_fetch_read_on_the_class_is_the_descriptor():
    # when
    descriptor = Essay.afetch
    # then
    assert isinstance(descriptor, AsyncFetch)


@pytest.mark.parametrize("name", ["afetch", "load"])
async def test_attach_adds_the_bound_call_to_a_model_that_cannot_declare_it(compile_env, name):
    # given
    AsyncFetch.attach(Note, name)
    note = saved(Note(pk=1, writer_id=7))
    compile_env.default.queue([WRITER_ROW])
    # when
    writer = await getattr(note, name)("writer", mode=AFETCH_ONE)
    # then
    assert writer.pk == 7


# -- refused descriptors and base managers; a non-MTI parent link ----------------------------


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
@pytest.mark.parametrize("case", OVERRIDE_NAMES)
async def test_a_descriptor_subclass_overriding_a_ported_method_is_refused(compile_env, case, mode):
    # given
    instances, attribute, method = override_case(case)
    # when
    outcome = await run(compile_env, instances[0], attribute, mode=mode)
    # then
    assert outcome.error_type == "NotImplementedError"
    assert f"overrides {method}" in outcome.message
    assert outcome.statements == []


async def test_a_descriptor_subclass_overriding_only_get_is_loaded_with_the_ported_logic(
    compile_env,
):
    # given
    peers = drafts(2)
    # when
    outcome = await run(compile_env, peers[0], "reviewer", [WRITER_ROW])
    # then
    assert outcome.value_pk == 7


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_a_base_manager_selecting_for_update_is_refused_on_both_paths(compile_env, mode):
    # when
    outcome = await run(compile_env, drafts(2)[0], "locked", mode=mode)
    # then: whatever the number of live peers
    assert outcome.error_type == "NotImplementedError"
    assert "select_for_update" in outcome.message
    assert outcome.statements == []


async def test_a_foreign_key_marked_parent_link_is_queried_not_built(compile_env):
    # given: no multi-table inheritance behind it
    peers = drafts(2)
    # when
    outcome = await run(compile_env, peers[0], "linked", [WRITER_ROW], mode=AFETCH_ONE)
    # then
    assert outcome.value_pk == 7
    assert len(outcome.statements) == 1


async def test_an_mti_parent_built_from_columns_through_a_locking_manager_is_not_refused(
    compile_env,
):
    # given: no query loads it, as in Django
    shops = locked_shops(2)
    # when
    outcome = await run(compile_env, shops[0], "lockedplace_ptr", mode=AFETCH_ONE)
    # then
    assert (outcome.value_pk, outcome.statements) == (1, [])


async def test_an_mti_parent_queried_through_a_locking_manager_is_refused(compile_env):
    # given: live peers, so AFETCH_PEERS takes the many-path, which would query
    shops = locked_shops(2)
    # when
    outcome = await run(compile_env, shops[0], "lockedplace_ptr")
    # then
    assert outcome.error_type == "NotImplementedError"
    assert outcome.statements == []


# -- a one-path `get()` that finds no row while another task acts (Decision 8) -----------------


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_a_missing_row_for_a_key_changed_during_the_await_loads_the_new_key(
    compile_env, mode
):
    # given: one live peer, so both modes take the one-path
    book = books(10)[0]
    # when: no row for 10; another task sets the key to 12 meanwhile
    outcome = await run_while_another_task_rekeys(
        compile_env, book, [12], [[], [AUTHOR_ROWS[12]]], mode
    )
    # then: what `book.author` returns now
    assert outcome.value_pk == 12
    assert outcome.params == [(10,), (12,)]


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_a_missing_row_for_both_keys_raises_does_not_exist_for_the_new_key(compile_env, mode):
    # given
    book = books(10)[0]
    # when
    outcome = await run_while_another_task_rekeys(compile_env, book, [12], [[], []], mode)
    # then: the related model's error, nothing cached
    assert (outcome.error_type, outcome.message) == (
        "DoesNotExist",
        "Author matching query does not exist.",
    )
    assert outcome.params == [(10,), (12,)]
    assert cached(book, "author") == "<missing>"


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_a_relation_cached_with_the_same_key_during_a_missing_row_is_returned(
    compile_env, mode
):
    # given
    book = books(10)[0]
    # when
    outcome, assigned = await run_while_another_task_caches_the_same_key(compile_env, book, mode)
    # then: no second statement
    assert outcome.value is assigned
    assert len(outcome.statements) == 1


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_multiple_objects_returned_propagates_even_when_the_key_changed(compile_env, mode):
    # given
    book = books(10)[0]
    # when: two rows for one key; the key changes meanwhile
    outcome = await run_while_another_task_rekeys(
        compile_env, book, [12], [[AUTHOR_ROWS[10], AUTHOR_ROWS[10]]], mode
    )
    # then
    assert outcome.error_type == "MultipleObjectsReturned"
    assert len(outcome.statements) == 1
    assert cached(book, "author") == "<missing>"


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_a_relation_cached_with_another_key_during_a_missing_row_is_returned(
    compile_env, mode
):
    # given
    book = books(10)[0]
    # when: `book.author = x` (key 12) while the `get()` for key 10 finds no row
    outcome, assigned = await run_while_another_task_caches_another_key(compile_env, book, mode)
    # then: the re-run's pre-checks serve it, no second statement
    assert outcome.value is assigned
    assert len(outcome.statements) == 1


@pytest.mark.parametrize(
    ("rekey", "expected"),
    [
        pytest.param(True, CoreEnd(None, False), id="key-changed"),
        pytest.param(False, CoreEnd("DoesNotExist", False), id="key-unchanged"),
    ],
)
def test_the_forward_fetch_one_core_drops_a_missing_row_only_when_the_key_changed(rekey, expected):
    # when
    end = fetch_one_core_after_a_miss(rekey=rekey)
    # then: nothing cached either way
    assert end == expected


def test_both_one_path_assignments_skip_when_skips_assignment_answers_true(monkeypatch):
    # given
    skip_every_assignment(monkeypatch)
    # when
    cached_flags = both_one_path_assignments()
    # then
    assert cached_flags == (False, False)


def test_the_forward_fetch_one_core_drops_a_miss_when_skips_assignment_answers_true(monkeypatch):
    # given: the key does not change, only the shared check says to skip
    skip_every_assignment(monkeypatch)
    # when
    end = fetch_one_core_after_a_miss(rekey=False)
    # then
    assert end == CoreEnd(None, False)


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
@pytest.mark.parametrize(
    "rows", [pytest.param([], id="no-row"), pytest.param([AUTHOR_ROWS[99]], id="row")]
)
async def test_a_none_another_task_caches_on_a_non_null_relation_during_the_one_path_raises(
    compile_env, mode, rows
):
    # given: one live peer, so both modes take the one-path
    book = books(99)[0]
    # when: another task caches None (key unchanged) during the `get()`
    outcome = await run_while_another_task_caches_none(compile_env, book, rows, mode)
    # then: what `book.author` raises now, on Django 6.1.3 as on 6.1.4
    assert (outcome.error_type, outcome.message) == (
        "RelatedObjectDoesNotExist",
        "Book has no author.",
    )
    assert len(outcome.statements) == 1


async def test_a_does_not_exist_raised_while_materializing_propagates_even_after_a_key_change(
    compile_env,
):
    # when: the row exists, `from_db()` raises the related model's `DoesNotExist`
    outcome, memo = await run_a_materialization_error_while_another_task_rekeys(compile_env)
    # then: only the no-row outcome is re-checked
    assert (outcome.error_type, outcome.message) == ("DoesNotExist", "raised while materializing")
    assert len(outcome.statements) == 1
    assert cached(memo, "writer") == "<missing>"


async def test_a_missing_row_raises_the_does_not_exist_of_the_queryset_s_model(compile_env):
    # when: a `get_queryset` override hands out a proxy's QuerySet
    outcome, letter = await run_a_missing_row_through_a_proxy_queryset(compile_env)
    # then: as Django's `get()` raises it, nothing cached
    assert is_proxy_writer_does_not_exist(outcome.error)
    assert outcome.message == "ProxyWriter matching query does not exist."
    assert len(outcome.statements) == 1
    assert cached(letter, "writer") == "<missing>"


async def test_an_overridden_is_cached_does_not_keep_afetch_loading(compile_env):
    # when: the descriptor's `is_cached` says True, the relation cache is empty, no row
    outcome = await run_a_missing_row_with_an_overridden_is_cached(compile_env)
    # then: Django's `DoesNotExist` after one statement, no second load
    assert (outcome.error_type, outcome.message) == (
        "DoesNotExist",
        "Writer matching query does not exist.",
    )
    assert len(outcome.statements) == 1


async def test_an_overridden_reverse_is_cached_does_not_keep_afetch_loading(compile_env):
    # when: the reverse descriptor's `is_cached` says True, the relation cache is empty, no row
    outcome = await run_a_missing_reverse_row_with_an_overridden_is_cached(compile_env)
    # then: Django's `RelatedObjectDoesNotExist` after one statement, no second load
    assert (outcome.error_type, outcome.message) == (
        "RelatedObjectDoesNotExist",
        "Writer has no always_badge.",
    )
    assert len(outcome.statements) == 1

"""`afetch()` over recording drivers (ADR-0010 Decisions 2, 3 and 8; no database): the dispatch over
the live peers, the paths answered without a statement, the errors raised before any, cancellation,
values another task assigns and keys it changes during the await, and `AsyncFetch`."""

import pickle

import pytest
from django.db.models import FETCH_ONE  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation import AFETCH_ONE, AFETCH_PEERS, AsyncFetch, afetch
from harness.catalog.models import Author, Book
from tests.support.afetch_unit import (
    AUTHOR_ROWS,
    ERROR_NAMES,
    PLACE_ROW,
    PROFILE_ROW,
    SCOPES,
    WRITER_ROW,
    Essay,
    Gathered,
    Note,
    authors,
    books,
    cached,
    cached_pks,
    cancelled_run,
    deferring,
    error_case,
    essays,
    expected_error,
    loaded,
    modes_and_peers,
    outside_its_own_peers,
    parent_built_from,
    prepared,
    profiles,
    restaurants,
    rows_for,
    run,
    run_while_another_task_assigns,
    run_while_another_task_rekeys,
    saved,
    share_one_peers_list,
    two_gathered_afetches,
)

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
    # then: `get()` of author 11 (its `LIMIT 21` is in the SQL)
    assert cached_pks(peers, "author") == ("<missing>", 11)
    assert outcome.params == [(11,)]


async def test_an_instance_without_live_peers_takes_the_one_path_under_afetch_peers(compile_env):
    # given: an unpickled instance has no peers list
    book = pickle.loads(pickle.dumps(books(10, 11)[0]))
    # when
    outcome = await run(compile_env, book, "author", [AUTHOR_ROWS[10]])
    # then
    assert outcome.params == [(10,)]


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
    # given: a parent built from its child's columns has no peers
    children = restaurants(6, 7)
    await afetch(children[0], "place_ptr", mode=AFETCH_ONE)
    parent = parent_built_from(children[0])
    # when
    outcome = await run(compile_env, parent, "owner", [AUTHOR_ROWS[10]])
    # then
    assert outcome.params == [(10,)]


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


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_a_reverse_one_to_one_is_loaded_with_its_back_pointer(compile_env, mode):
    # given
    parents = authors(10, 11)
    # when
    outcome = await run(compile_env, parents[0], "profile", [PROFILE_ROW], mode=mode)
    # then
    assert outcome.value_pk == 1
    assert cached(outcome.value, "author") is parents[0]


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
    assert (outcome.error_type, expected_error(name)[1] in outcome.message) == (
        expected_error(name)[0],
        True,
    )
    assert outcome.statements == []


async def test_an_unknown_name_raises_attribute_error_naming_the_attribute(compile_env):
    # when
    outcome = await run(compile_env, books(10)[0], "nothing")
    # then: as `getattr` raises it
    assert outcome.attribute_error == ("nothing", 1)


@pytest.mark.parametrize("mode", ["AFETCH_PEERS", None, 1])
async def test_a_mode_that_is_no_afetch_mode_raises_type_error(compile_env, mode):
    # when
    outcome = await run(compile_env, books(10)[0], "author", mode=mode)
    # then
    assert outcome.error_type == "TypeError"
    assert "AFETCH_ONE or AFETCH_PEERS" in outcome.message


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_a_deferred_key_of_the_instance_is_refused_before_any_statement(compile_env, mode):
    # given
    peers = deferring(books(10, 11), "author_id", 0)
    # when
    outcome = await run(compile_env, peers[0], "author", mode=mode)
    # then
    assert (outcome.error_type, "issue #15" in outcome.message) == ("NotImplementedError", True)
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


async def test_a_dangling_key_raises_does_not_exist_on_the_one_path(compile_env):
    # given
    book = books(99)[0]
    # when
    outcome = await run(compile_env, book, "author", [])
    # then: nothing cached
    assert (outcome.error_type, outcome.message) == (
        "DoesNotExist",
        "Author matching query does not exist.",
    )
    assert cached(book, "author") == "<missing>"


# -- cancellation and other tasks -------------------------------------------------------------


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_a_cancelled_afetch_leaves_every_relation_cache_unchanged(compile_env, mode):
    # given
    peers = books(10, 11)
    # when
    outcome = await cancelled_run(compile_env, peers[0], "author", mode)
    # then
    assert outcome.cancelled is True
    assert cached_pks(peers, "author") == ("<missing>", "<missing>")


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_a_value_another_task_assigns_during_the_await_is_kept_and_returned(
    compile_env, mode
):
    # given
    peers = books(10, 11)
    # when
    outcome, assigned = await run_while_another_task_assigns(compile_env, peers, mode)
    # then
    assert outcome.value is assigned
    assert cached(peers[0], "author") is assigned


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_an_instance_re_keyed_during_the_await_is_loaded_again_in_the_same_mode(
    compile_env, mode
):
    # given
    peers = books(10, 11)
    rows = [rows_for(peers, mode), [AUTHOR_ROWS[12]]]
    # when
    outcome = await run_while_another_task_rekeys(compile_env, peers[0], [12], rows, mode)
    # then: the second load asks for the current key, on the call's path
    assert outcome.value_pk == 12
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

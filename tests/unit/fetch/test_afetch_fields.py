"""`afetch()` of deferred fields and the nested attname loads over recording drivers (ADR-0010
Decisions 2, 4 and 8; no database): the requests of both field paths and the batches, the paths
answered without a statement, values another task writes and pks it changes during the await,
cancellation, the keys a relation loads first, and the refusals."""

import pytest

from asyncopation import AFETCH_ONE, AFETCH_PEERS
from tests.support.afetch_fields import (
    Coupled,
    Curious,
    Follower,
    HeightPhoto,
    OldFussy,
    Owner,
    Pair,
    PlainPhoto,
    RestoreAborted,
    RLinked,
    Watched,
    WidthPhoto,
    aborting_restore,
    author_rows,
    badges_without_code,
    batch_size_of,
    cache_relation,
    cancelled_during,
    coupled_without_keys,
    covers,
    deferred_on,
    doodles,
    emailless_authors,
    evaluated,
    failing_restore,
    fetch_many_requests,
    fetch_one_requests,
    field_write_back,
    forget,
    fussy_without_note,
    holder_without_card_id,
    image_peers,
    is_field_file,
    keyless_books,
    ledger_without_owner_id,
    ledgers_without_owner_id,
    loaded_photo,
    loaded_sheet,
    locked_ledger_without_writer_id,
    locked_writers,
    mode_and_peers,
    notes_of,
    optional_ledger_without_owner_id,
    outside_its_own_peers_with_email_deferred,
    pads,
    photos,
    prefetched_rows,
    prefetched_shop,
    prefetching_peers,
    rboth_without_owner_id,
    rboths_without_owner_id,
    read_during,
    refreshed_book,
    reloaded_coupled,
    restaurants_without_parent_id,
    run,
    run_at,
    run_on,
    run_while,
    seen_while,
    sheets,
    sketchbooks,
    snapshot,
    title_rows,
    two_parents_without_second_link,
    unnamed_restaurants,
    unsaved,
    untitled_articles,
    untitled_books,
    values_of,
    with_a_duplicate,
    with_a_second_call,
    with_cached_author,
    with_cached_parent,
    with_prefetched_entry,
    without_db,
    without_note,
)
from tests.support.afetch_unit import (
    authors,
    books,
    cached,
    deferring,
    drafts,
    live_peer_count,
    prepared,
    sql_of,
)
from tests.support.engine.scopeless import OTHER

MODES = [pytest.param(AFETCH_PEERS, id="peers"), pytest.param(AFETCH_ONE, id="one")]
MODE_IDS = ["peers", "one"]
# Where Django's sync path ends under the unit settings (a fake engine, no backend): on a database it
# is `SynchronousOnlyOperation` (tests/integration/test_afetch_construction.py).
UNIT_SYNC_PATH_ERROR = "ImproperlyConfigured"
PASSPORT_ROWS = {10: (1, "ann@example.com", "P0010"), 11: (2, "bob@example.com", "P0011")}

# -- the two paths ----------------------------------------------------------------------------


async def test_afetch_peers_loads_a_deferred_field_of_every_peer_in_one_statement(compile_env):
    # given
    peers = untitled_books(3)
    # when
    outcome = await run(compile_env, peers[0], "title", title_rows(1, 2, 3))
    # then
    assert outcome.value == "title-1"
    assert values_of(peers, "title") == ("title-1", "title-2", "title-3")
    assert len(outcome.statements) == 1
    assert outcome.params == [(1, 2, 3)]


async def test_afetch_one_reloads_the_field_of_the_instance_only(compile_env):
    # given
    peers = untitled_books(3)
    # when
    outcome = await run(compile_env, peers[0], "title", title_rows(1), mode=AFETCH_ONE)
    # then: Django's `refresh_from_db(fields=["title"])` query, LIMIT included
    assert outcome.value == "title-1"
    assert deferred_on(peers, "title") == (False, True, True)
    assert "LIMIT 21" in sql_of(outcome)


def test_the_many_path_asks_for_the_batch_size_once_then_evaluates():
    # when
    requests = fetch_many_requests(untitled_books(3), "title", [100, title_rows(1, 2, 3)])
    # then: `bulk_batch_size([opts.pk], id_list)` of the values_list QuerySet's alias
    assert requests.kinds == ["BatchSize", "Evaluate"]
    assert requests.batch_request == ("default", 3)
    assert requests.batch_field_names == ["id"]


def test_the_one_path_evaluates_one_get():
    # when
    requests = fetch_one_requests(untitled_books(1)[0], "title", [refreshed_book(1)])
    # then
    assert requests.kinds == ["Evaluate"]


async def test_a_batch_size_smaller_than_the_id_list_splits_it_into_sequential_statements(
    compile_env, monkeypatch
):
    # given: five ids, the first twice (in_bulk keeps the duplicate)
    batch_size_of(monkeypatch, 2)
    peers = with_a_duplicate(untitled_books(4))
    # when
    outcome = await run(
        compile_env, peers[0], "title", title_rows(1, 2), title_rows(3, 4), title_rows(1)
    )
    # then
    assert outcome.params == [(1, 2), (3, 4), (1,)]
    assert values_of(peers, "title") == ("title-1", "title-2", "title-3", "title-4", "title-1")


# -- answered without a statement -------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
async def test_a_loaded_field_costs_no_statement(compile_env, mode):
    # given
    book = books(10)[0]
    # when
    outcome = await run(compile_env, book, "title", mode=mode)
    # then
    assert outcome.value == "book-1"
    assert outcome.statements == []


@pytest.mark.parametrize("mode", MODES)
async def test_an_unsaved_instance_raises_django_s_attribute_error(compile_env, mode):
    # given
    book = unsaved(untitled_books(1)[0])
    # when
    outcome = await run(compile_env, book, "title", mode=mode)
    # then
    assert (outcome.error_type, outcome.message) == (
        "AttributeError",
        "Cannot retrieve deferred field 'title' from an unsaved model.",
    )
    assert outcome.statements == []


@pytest.mark.parametrize("mode", MODES)
async def test_the_parent_chain_answers_an_mti_parent_pk_without_a_statement(compile_env, mode):
    # given
    children = restaurants_without_parent_id(6, 7)
    # when
    outcome = await run(compile_env, children[0], "id", mode=mode)
    # then
    assert outcome.value == 6
    assert deferred_on(children, "id") == (False, True)
    assert outcome.statements == []


async def test_a_deferred_second_parent_link_is_loaded_before_the_parent_chain_answers(
    compile_env,
):
    # given: multiple inheritance, the link to the second parent deferred
    child = two_parents_without_second_link()
    # when
    outcome = await run(compile_env, child, "second_id", [(8, 3)])
    # then: one statement loads the link, then the parent chain answers without one
    assert outcome.value == 8
    assert len(outcome.statements) == 1
    assert "secondparent_ptr_id" in sql_of(outcome)


async def test_a_prefetched_objects_entry_named_like_the_field_is_dropped_without_a_statement(
    compile_env,
):
    # given
    book = untitled_books(1)[0]
    cache = with_prefetched_entry(book, "title")
    # when
    outcome = await run(compile_env, book, "title", mode=AFETCH_ONE)
    # then: Django's `refresh_from_db` deletes the entry and returns, `__get__` raises
    assert (outcome.error_type, outcome.message) == (
        "DoesNotExist",
        "Book matching query does not exist.",
    )
    assert cache == {}
    assert outcome.statements == []


# -- vanished rows ----------------------------------------------------------------------------


async def test_a_vanished_row_raises_does_not_exist_on_the_one_path(compile_env):
    # given
    book = untitled_books(2)[0]
    # when
    outcome = await run(compile_env, book, "title", [], mode=AFETCH_ONE)
    # then
    assert (outcome.error_type, outcome.message) == (
        "DoesNotExist",
        "Book matching query does not exist.",
    )
    assert len(outcome.statements) == 1


async def test_a_vanished_requester_row_raises_on_the_many_path_after_loading_the_peers(
    compile_env,
):
    # given
    peers = untitled_books(3)
    # when
    outcome = await run(compile_env, peers[0], "title", title_rows(2, 3))
    # then
    assert outcome.error_type == "DoesNotExist"
    assert values_of(peers, "title") == ("<deferred>", "title-2", "title-3")


async def test_a_vanished_peer_row_leaves_that_peer_deferred(compile_env):
    # given
    peers = untitled_books(3)
    # when
    outcome = await run(compile_env, peers[0], "title", title_rows(1, 3))
    # then
    assert outcome.value == "title-1"
    assert deferred_on(peers, "title") == (False, True, False)


async def test_an_unsaved_peer_is_left_out_of_the_many_path(compile_env):
    # given
    peers = untitled_books(3)
    unsaved(peers[1])
    # when
    outcome = await run(compile_env, peers[0], "title", title_rows(1, 3))
    # then: Django's `_is_pk_set()` filter
    assert outcome.params == [(1, 3)]
    assert deferred_on(peers, "title") == (False, True, False)


def test_the_many_path_asks_the_batch_size_for_the_saved_peers_only():
    # given
    peers = untitled_books(3)
    unsaved(peers[1])
    # when
    requests = fetch_many_requests(peers, "title", [100, title_rows(1, 3)])
    # then: `in_bulk` gets the pks of the saved peers (Django's `_is_pk_set()` filter)
    assert requests.batch_request == ("default", 2)


async def test_the_many_path_reads_the_table_of_the_model_declaring_the_field(compile_env):
    # given: `name` is declared by `Place`, the parent of `Restaurant`
    peers = unnamed_restaurants(6, 7)
    # when
    outcome = await run(compile_env, peers[0], "name", [(6, "place-6"), (7, "place-7")])
    # then: `field.model._base_manager`, as Django's `fetch_many`
    assert outcome.value == "place-6"
    assert 'FROM "catalog_place"' in sql_of(outcome)
    assert "catalog_restaurant" not in sql_of(outcome)


@pytest.mark.parametrize("mode", MODES)
async def test_a_field_loads_through_the_base_manager_not_the_default_one(compile_env, mode):
    # given: a default manager that hides unpublished rows
    peers = untitled_articles(1, 2)
    # when
    outcome = await run(compile_env, peers[0], "title", [(1, "draft"), (2, "note")], mode=mode)
    # then: `_base_manager`, as both of Django's fetchers use
    assert "published" not in sql_of(outcome)


# -- the write-back ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
async def test_loading_a_key_attname_clears_the_cached_relation(compile_env, mode):
    # given
    book = keyless_books(10)[0]
    with_cached_author(book)
    # when
    outcome = await run(compile_env, book, "author_id", [(1, 10)], mode=mode)
    # then
    assert outcome.value == 10
    assert cached(book, "author") == "<missing>"


async def test_loading_a_field_of_an_mti_child_clears_its_cached_parent_link(compile_env):
    # given
    restaurant = unnamed_restaurants(6)[0]
    with_cached_parent(restaurant)
    # when
    outcome = await run(compile_env, restaurant, "name", [("place-6", 6)], mode=AFETCH_ONE)
    # then: Django's write-back rewrites the pk, a relation, and clears its cache
    assert outcome.value == "place-6"
    assert cached(restaurant, "place_ptr") == "<missing>"


# -- other tasks during the await (Decision 8) ------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "rows"),
    [(AFETCH_PEERS, title_rows(1, 2)), (AFETCH_ONE, title_rows(1))],
    ids=MODE_IDS,
)
async def test_a_value_another_task_writes_during_the_load_is_kept(compile_env, mode, rows):
    # given
    peers = untitled_books(2)
    # when
    outcome = await run_while(
        compile_env,
        peers[0],
        "title",
        lambda: setattr(peers[0], "title", "meanwhile"),
        rows,
        mode=mode,
    )
    # then
    assert outcome.value == "meanwhile"
    assert len(outcome.statements) == 1


async def test_a_peer_re_keyed_during_the_many_path_stays_deferred(compile_env):
    # given
    peers = untitled_books(3)
    # when
    outcome = await run_while(
        compile_env, peers[0], "title", lambda: setattr(peers[1], "pk", 9), title_rows(1, 2, 3)
    )
    # then: the row of its old pk is not its own any more
    assert outcome.value == "title-1"
    assert deferred_on(peers, "title") == (False, True, False)


async def test_a_requester_re_keyed_during_the_many_path_is_loaded_again_for_its_new_key(
    compile_env,
):
    # given
    peers = untitled_books(3)
    # when
    outcome = await run_while(
        compile_env,
        peers[0],
        "title",
        lambda: setattr(peers[0], "pk", 9),
        title_rows(1, 2, 3),
        title_rows(9),
    )
    # then
    assert outcome.value == "title-9"
    assert outcome.params == [(1, 2, 3), (9,)]


async def test_a_requester_re_keyed_while_the_one_path_finds_no_row_is_loaded_again(compile_env):
    # given
    book = untitled_books(1)[0]
    # when
    outcome = await run_while(
        compile_env,
        book,
        "title",
        lambda: setattr(book, "pk", 9),
        [],
        title_rows(9),
        mode=AFETCH_ONE,
    )
    # then: no DoesNotExist for the pk it no longer has
    assert outcome.value == "title-9"
    assert len(outcome.statements) == 2


async def test_a_requester_re_keyed_while_the_one_path_finds_its_old_row_is_loaded_again(
    compile_env,
):
    # given
    book = untitled_books(1)[0]
    # when: the first statement finds the old pk's row
    outcome = await run_while(
        compile_env,
        book,
        "title",
        lambda: setattr(book, "pk", 9),
        title_rows(1),
        title_rows(9),
        mode=AFETCH_ONE,
    )
    # then: the old row is not written back (Django's would reset the pk to 1)
    assert outcome.value == "title-9"
    assert book.pk == 9
    assert outcome.params == [(1,), (9,)]


async def test_a_value_written_while_the_one_path_finds_no_row_is_returned(compile_env):
    # given
    book = untitled_books(1)[0]
    # when
    outcome = await run_while(
        compile_env, book, "title", lambda: setattr(book, "title", "meanwhile"), [], mode=AFETCH_ONE
    )
    # then: no DoesNotExist for a field the instance has now
    assert outcome.value == "meanwhile"
    assert len(outcome.statements) == 1


async def test_a_peer_whose_key_is_deferred_again_during_the_relation_many_path_stays_uncached(
    compile_env,
):
    # given
    peers = authors(10, 11)
    # when: another task defers peer 11's email (the passport's to_field) during the query
    outcome = await run_while(
        compile_env,
        peers[0],
        "passport",
        lambda: forget(peers[1], "email"),
        [(1, "10@x", "P1"), (2, "11@x", "P2")],
    )
    # then: its key is not read (no FieldFetchBlocked) and it is left uncached
    assert outcome.value_pk == 1
    assert cached(peers[1], "passport") == "<missing>"
    assert deferred_on(peers, "email") == (False, True)


async def test_a_peer_whose_pk_is_deferred_again_during_the_many_path_stays_deferred(compile_env):
    # given
    peers = untitled_books(3)
    # when: another task defers peer 2's pk during the query
    outcome = await run_while(
        compile_env, peers[0], "title", lambda: forget(peers[1], "id"), title_rows(1, 2, 3)
    )
    # then: its pk is not read through its descriptor; the others are filled
    assert outcome.value == "title-1"
    assert deferred_on(peers, "title") == (False, True, False)


async def test_a_requester_whose_pk_is_deferred_again_during_the_one_path_raises_once(
    compile_env,
):
    # given
    book = untitled_books(1)[0]
    # when: another task defers its pk during the get()
    outcome = await run_while(
        compile_env, book, "title", lambda: forget(book, "id"), title_rows(1), mode=AFETCH_ONE
    )
    # then: nothing written back; `__get__` runs again and its pk check (`_is_pk_set`) raises, as
    # Django's own does for a deferred pk (its `_check_parent_chain` finds no parent link): no loop
    assert outcome.error_type == "AttributeError"
    assert len(outcome.statements) == 1
    assert deferred_on([book], "title") == (True,)


async def test_a_peer_whose_fk_is_deferred_again_during_the_relation_many_path_stays_uncached(
    compile_env,
):
    # given
    peers = books(10, 11)
    # when: another task defers peer 2's `author_id` during the query
    outcome = await run_while(
        compile_env, peers[0], "author", lambda: forget(peers[1], "author_id"), author_rows(10, 11)
    )
    # then
    assert outcome.value_pk == 10
    assert cached(peers[1], "author") == "<missing>"


async def test_a_requester_whose_key_is_deferred_again_during_the_many_path_reloads_it(
    compile_env,
):
    # given
    peers = books(10, 11)
    # when: another task defers the requester's `author_id` during the query
    outcome = await run_while(
        compile_env,
        peers[0],
        "author",
        lambda: forget(peers[0], "author_id"),
        author_rows(10, 11),
        [(1, 10)],
        author_rows(10),
    )
    # then: left uncached; its key loads again, then the relation, with no FieldFetchBlocked
    assert outcome.value_pk == 10
    assert len(outcome.statements) == 3


async def test_a_peer_re_keyed_to_another_peer_s_pk_in_the_batch_stays_deferred(compile_env):
    # given
    peers = untitled_books(3)
    # when: its new pk is in the batch (Django's loop would give it that row's value)
    outcome = await run_while(
        compile_env, peers[0], "title", lambda: setattr(peers[1], "pk", 3), title_rows(1, 2, 3)
    )
    # then
    assert outcome.value == "title-1"
    assert values_of(peers, "title") == ("title-1", "<deferred>", "title-3")


async def test_the_one_path_copies_the_alias_onto_an_instance_without_one(compile_env):
    # given
    book = without_db(untitled_books(1)[0])
    # when
    outcome = await run(compile_env, book, "title", title_rows(1), mode=AFETCH_ONE)
    # then: `_state.db = db_instance._state.db`, as Django's write-back
    assert outcome.value == "title-1"
    assert book._state.db == "default"


@pytest.mark.parametrize(
    ("mode", "rows"),
    [(AFETCH_PEERS, title_rows(1, 2)), (AFETCH_ONE, title_rows(1))],
    ids=MODE_IDS,
)
async def test_a_field_load_runs_on_the_alias_the_instance_was_loaded_from(compile_env, mode, rows):
    # given
    peers = untitled_books(2, alias=OTHER)
    # when
    outcome = await run_on(compile_env.other, compile_env, peers[0], "title", rows, mode=mode)
    # then
    assert outcome.value == "title-1"
    assert (len(compile_env.default.statements), len(compile_env.other.statements)) == (0, 1)


def test_the_many_path_asks_the_instances_alias_for_the_batch_size():
    # when
    requests = fetch_many_requests(untitled_books(2, alias=OTHER), "title", [100, title_rows(1, 2)])
    # then
    assert requests.batch_request == (OTHER, 2)


# -- refresh_from_db's instance (Decision 3) --------------------------------------------------


async def test_objects_the_one_path_copies_from_a_select_related_base_manager_raise_on_fetch(
    compile_env,
):
    # given
    ledger = ledger_without_owner_id()
    # when: id, owner_id, then the owner's columns
    outcome = await run(compile_env, ledger, "owner_id", [(1, 7, 7, "own")], mode=AFETCH_ONE)
    # then: the owner the write-back copied is in the raising mode (one peers list of its own)
    assert outcome.value == 7
    assert mode_and_peers(cached(ledger, "owner")) == ("FetchRaisePeers", 1)


# -- a relation after its key's write-back (Decision 2's nested load) -------------------------

COPY = [(1, 7, 7, "copy")]  # `refresh_from_db`'s get(): id, owner_id, then the owner's columns
LOADED = [(7, "loaded")]  # the relation's own get()


@pytest.mark.parametrize("mode", MODES)
async def test_a_relation_the_key_s_write_back_copied_is_loaded_again_as_in_django(
    compile_env, mode
):
    # given: `owner_id` deferred, a base manager that follows `owner`, one live peer
    ledger = ledger_without_owner_id()
    assert live_peer_count(ledger) == 1
    # when
    outcome = await run(compile_env, ledger, "owner", COPY, LOADED, mode=mode)
    # then: Django's `__get__` read the cache before the key: its second statement's object
    assert len(outcome.statements) == 2
    assert str(outcome.value) == "loaded"
    assert cached(ledger, "owner") is outcome.value


@pytest.mark.parametrize("mode", MODES)
async def test_a_one_to_one_loaded_after_its_key_s_write_back_points_back_at_the_requester(
    compile_env, mode
):
    # given
    holder = holder_without_card_id()
    # when
    outcome = await run(
        compile_env, holder, "card", [(1, 5, 5, "copy")], [(5, "loaded")], mode=mode
    )
    # then: not the copy, whose reverse cache holds `refresh_from_db`'s instance
    assert len(outcome.statements) == 2
    assert str(outcome.value) == "loaded"
    assert cached(outcome.value, "holder") is holder


@pytest.mark.parametrize("mode", MODES)
async def test_a_relation_another_task_assigns_during_the_key_load_is_kept(compile_env, mode):
    # given
    ledger = ledger_without_owner_id()
    assigned = Owner(pk=7, name="assigned")
    # when: `ledger.owner = assigned` (key and cache) during the key's get(): no write-back
    outcome = await run_at(
        compile_env, ledger, "owner", 1, lambda: setattr(ledger, "owner", assigned), COPY, mode=mode
    )
    # then
    assert outcome.value is assigned
    assert len(outcome.statements) == 1


async def test_a_relation_another_task_assigns_during_the_many_path_key_load_is_kept(compile_env):
    # given: two live peers, so the key loads with one in_bulk (no write-back, no copy)
    peers = ledgers_without_owner_id(2)
    assigned = Owner(pk=7, name="assigned")
    # when
    outcome = await run_at(
        compile_env,
        peers[0],
        "owner",
        1,
        lambda: setattr(peers[0], "owner", assigned),
        [(1, 7), (2, 7)],
    )
    # then
    assert outcome.value is assigned
    assert len(outcome.statements) == 1


@pytest.mark.parametrize("mode", MODES)
async def test_a_null_copy_from_the_key_s_write_back_is_answered_without_a_relation_query(
    compile_env, mode
):
    # given: a null key, whose reload caches None through the `select_related` base manager
    ledger = optional_ledger_without_owner_id()
    # when
    outcome = await run(compile_env, ledger, "owner", [(1, None, None, None)], mode=mode)
    # then: Django's null check, after the key's statement only
    assert outcome.error is None
    assert outcome.value is None
    assert cached(ledger, "owner") is None
    assert len(outcome.statements) == 1


LINK = [(7, 3)]  # the parent-chain link's refresh: `rsecond_ptr_id`, then the pk


@pytest.mark.parametrize("mode", MODES)
async def test_a_key_answered_by_the_parent_chain_loads_the_link_then_the_relation(
    compile_env, mode
):
    # given: `owner_id` is the second parent's pk, read through the deferred link
    child = rboth_without_owner_id()
    # when
    outcome = await run(compile_env, child, "owner", LINK, LOADED, mode=mode)
    # then: the link's statement, then the relation's, for the key the chain answered
    assert len(outcome.statements) == 2
    assert '"rsecond_ptr_id"' in sql_of(outcome, 0)
    assert 'FROM "afetch_fields_owner"' in sql_of(outcome, 1)
    assert outcome.params[1] == (7,)
    assert str(outcome.value) == "loaded"
    assert cached(child, "owner") is outcome.value


@pytest.mark.parametrize("assigned_pk", [7, None], ids=["saved", "unsaved"])
@pytest.mark.parametrize("mode", MODES)
async def test_a_relation_another_task_assigns_during_a_parent_chain_link_load_is_kept(
    compile_env, mode, assigned_pk
):
    # given
    child = rboth_without_owner_id()
    assigned = Owner(pk=assigned_pk, name="assigned")
    # when: `child.owner = assigned` during the link's statement, whose write-back skips `owner`
    outcome = await run_at(
        compile_env, child, "owner", 1, lambda: setattr(child, "owner", assigned), LINK, mode=mode
    )
    # then: never taken off the instance (Decision 8)
    assert outcome.value is assigned
    assert len(outcome.statements) == 1
    assert '"rsecond_ptr_id"' in sql_of(outcome, 0)


async def test_a_relation_another_task_assigns_during_a_peers_link_load_is_kept(compile_env):
    # given: two live peers, so the link loads with one in_bulk (no write-back)
    peers = rboths_without_owner_id(2)
    assert live_peer_count(peers[0]) == 2
    assigned = Owner(pk=7, name="assigned")
    # when
    outcome = await run_at(
        compile_env,
        peers[0],
        "owner",
        1,
        lambda: setattr(peers[0], "owner", assigned),
        [(3, 7), (4, 8)],
    )
    # then
    assert outcome.value is assigned
    assert len(outcome.statements) == 1


@pytest.mark.parametrize("mode", MODES)
async def test_a_covering_link_write_back_s_copy_is_taken_off_as_django_ignores_it(
    compile_env, mode
):
    # given: `owner_obj` is not concrete, so the link's write-back processes its cache and copies
    # the owner a `post_init` handler cached on `refresh_from_db`'s instance
    child = rboth_without_owner_id(RLinked)
    # when
    outcome = await run(compile_env, child, "owner_obj", LINK, LOADED, mode=mode)
    # then: Django's second statement, whose object is cached
    assert len(outcome.statements) == 2
    assert str(outcome.value) == "loaded"
    assert cached(child, "owner_obj") is outcome.value


@pytest.mark.parametrize(
    ("assigned_pk", "relation_rows", "expected", "relation_params"),
    [
        (7, [[(7, "loaded")]], (None, "loaded"), [(7,)]),
        (8, [[(8, "other")]], (None, "other"), [(8,)]),
        (None, [], ("RelatedObjectDoesNotExist", "None"), []),
    ],
    ids=["saved", "another-pk", "unsaved"],
)
@pytest.mark.parametrize("mode", MODES)
async def test_a_covering_link_write_back_replaces_what_another_task_assigned_meanwhile(
    compile_env, mode, assigned_pk, relation_rows, expected, relation_params
):
    # given: the link's write-back processes `owner_obj` (not concrete) and copies the handler's
    child = rboth_without_owner_id(RLinked)
    assigned = Owner(pk=assigned_pk, name="assigned")
    # when: another task assigns `owner_obj` during the link's statement
    outcome = await run_at(
        compile_env,
        child,
        "owner_obj",
        1,
        lambda: setattr(child, "owner_obj", assigned),
        LINK,
        *relation_rows,
        mode=mode,
    )
    # then: replaced as `refresh_from_db` replaces it (Decision 8's exception): the relation's own
    # statement; for an unsaved assignment the None key it wrote is kept and answered (Django
    # would store the link's value that `_check_parent_chain` returns over it: a recorded difference)
    assert (outcome.error_type, str(outcome.value)) == expected
    assert outcome.params[1:] == relation_params


@pytest.mark.parametrize("mode", MODES)
async def test_a_covering_link_write_back_s_replaced_assignment_never_comes_back_on_an_error_exit(
    compile_env, mode
):
    # given
    child = rboth_without_owner_id(RLinked)
    assigned = Owner(pk=7, name="assigned")
    # when: assigned during the link's statement; the relation's own get() then finds no row
    outcome = await run_at(
        compile_env,
        child,
        "owner_obj",
        1,
        lambda: setattr(child, "owner_obj", assigned),
        LINK,
        [],
        mode=mode,
    )
    # then: what is put back is the write-back's copy, which replaced the assignment
    assert outcome.error_type == "DoesNotExist"
    assert str(cached(child, "owner_obj")) == "handler copy"


async def test_a_key_answered_by_the_parent_chain_on_the_many_path_loads_every_peer_s_relation(
    compile_env,
):
    # given: two live peers
    peers = rboths_without_owner_id(2)
    assert live_peer_count(peers[0]) == 2
    # when
    outcome = await run(compile_env, peers[0], "owner", [(3, 7), (4, 8)], [(7, "a"), (8, "b")])
    # then: one in_bulk of the links, then the owners of both keys the chain answered
    assert len(outcome.statements) == 2
    assert '"rsecond_ptr_id"' in sql_of(outcome, 0)
    assert outcome.params[1] == (7, 8)
    assert (str(outcome.value), str(cached(peers[1], "owner"))) == ("a", "b")


def test_a_key_column_s_write_back_covers_its_foreign_object():
    # given
    coupled = coupled_without_keys(1)[0]
    # when: `refresh_from_db(fields=["px"])`'s write-back
    write_back = field_write_back(coupled, "px", reloaded_coupled(px=5))
    # then: Django's loop processes the non-concrete `pair` (what the next tests rely on)
    assert covers(write_back, Coupled, "pair")


async def test_two_deferred_key_columns_of_peers_load_with_one_in_bulk_each_then_the_relation(
    compile_env,
):
    # given
    peers = coupled_without_keys(2)
    assert live_peer_count(peers[0]) == 2
    # when
    outcome = await run(
        compile_env,
        peers[0],
        "pair",
        [(1, 5), (2, 5)],
        [(1, 6), (2, 7)],
        [(9, 5, 6), (10, 5, 7)],
    )
    # then
    assert len(outcome.statements) == 3
    assert (str(outcome.value), str(cached(peers[1], "pair"))) == ("pair 9", "pair 10")


@pytest.mark.parametrize("mode", MODES)
async def test_two_deferred_key_columns_load_one_after_the_other_then_the_relation(
    compile_env, mode
):
    # given
    coupled = coupled_without_keys(1)[0]
    # when
    outcome = await run(compile_env, coupled, "pair", [(1, 5)], [(1, 6)], [(9, 5, 6)], mode=mode)
    # then: each key column's own statement, in Django's order, then the relation's
    assert len(outcome.statements) == 3
    assert ('"px"' in sql_of(outcome, 0), '"py"' in sql_of(outcome, 1)) == (True, True)
    assert outcome.params[2] == (5, 6)
    assert str(outcome.value) == "pair 9"


@pytest.mark.parametrize("mode", MODES)
async def test_a_relation_assigned_during_the_second_key_column_s_load_is_kept(compile_env, mode):
    # given: the first column's write-back covers `pair` (not concrete)
    coupled = coupled_without_keys(1)[0]
    assigned = Pair(pk=9, x=5, y=6)
    # when: `coupled.pair = assigned` (both columns and the cache) during the second column's
    # statement, whose write-back is then skipped
    outcome = await run_at(
        compile_env,
        coupled,
        "pair",
        2,
        lambda: setattr(coupled, "pair", assigned),
        [(1, 5)],
        [(1, 6)],
        mode=mode,
    )
    # then: only the last await's write-back counts; the first one's never takes it off
    assert outcome.value is assigned
    assert len(outcome.statements) == 2


async def test_a_parent_another_task_caches_during_a_field_load_is_cleared_by_its_write_back(
    compile_env,
):
    # given
    restaurant = unnamed_restaurants(6)[0]
    # when: another task caches the parent link during the field's own statement
    outcome = await run_at(
        compile_env,
        restaurant,
        "name",
        1,
        lambda: with_cached_parent(restaurant),
        [("place-6", 6)],
        mode=AFETCH_ONE,
    )
    # then: Decision 8's exception: the write-back clears it, as `refresh_from_db` does
    assert outcome.value == "place-6"
    assert cached(restaurant, "place_ptr") == "<missing>"


@pytest.mark.parametrize("mode", MODES)
async def test_a_nullable_relation_keeps_the_none_key_another_task_wrote_during_the_link_load(
    compile_env, mode
):
    # given: `owner_or_none`, a nullable non-concrete relation over the same key
    child = rboth_without_owner_id(RLinked)
    unsaved_owner = Owner(name="unsaved")
    # when: another task assigns an unsaved owner (the key None) during the link's statement
    outcome = await run_at(
        compile_env,
        child,
        "owner_or_none",
        1,
        lambda: setattr(child, "owner_or_none", unsaved_owner),
        LINK,
        mode=mode,
    )
    # then: the assignment is gone (replaced, then taken off); the None key is kept and answered (Decision 2's
    # recorded difference: Django would store the link's value and load owner 7)
    assert (outcome.error_type, outcome.value) == (None, None)
    assert len(outcome.statements) == 1


@pytest.mark.parametrize("mode", MODES)
async def test_an_earlier_write_back_never_takes_off_what_another_task_cached_later(
    compile_env, mode
):
    # given: the link's write-back covers `owner_obj`, but the link is null, so the key is then
    # loaded on its own
    child = rboth_without_owner_id(RLinked)
    assigned = Owner(pk=7, name="assigned")
    # when: another task assigns `owner_obj` during the key's own statement (its write-back is
    # skipped: the key appeared)
    outcome = await run_at(
        compile_env,
        child,
        "owner_obj",
        2,
        lambda: setattr(child, "owner_obj", assigned),
        [(None, 3)],
        [(7, 3)],
        mode=mode,
    )
    # then: the link's write-back is not the last await's; nothing is taken off
    assert outcome.value is assigned
    assert len(outcome.statements) == 2
    assert '"owner_id"' in sql_of(outcome, 1)


@pytest.mark.parametrize("mode", MODES)
async def test_a_relation_another_task_caches_during_the_relation_load_is_kept(compile_env, mode):
    # given
    ledger = ledger_without_owner_id()
    replaced = Owner(pk=7, name="replaced")
    # when: the copy replaced during the relation's get()
    outcome = await run_at(
        compile_env,
        ledger,
        "owner",
        2,
        lambda: cache_relation(ledger, "owner", replaced),
        COPY,
        LOADED,
        mode=mode,
    )
    # then: Decision 8, never overwritten
    assert outcome.value is replaced
    assert len(outcome.statements) == 2


@pytest.mark.parametrize("mode", MODES)
async def test_the_copy_is_off_the_instance_while_the_relation_loads(compile_env, mode):
    # given
    ledger = ledger_without_owner_id()
    # when: plain attribute access during the relation's get()
    outcome, read = await read_during(
        compile_env, ledger, "owner", 2, lambda: ledger.owner, COPY, LOADED, mode=mode
    )
    # then: an uncached relation, as for any one-path; the call assigns afterwards
    assert read == "FieldFetchBlocked"
    assert str(outcome.value) == "loaded"
    assert cached(ledger, "owner") is outcome.value


@pytest.mark.parametrize("mode", MODES)
async def test_a_second_call_during_the_relation_load_loads_it_itself_and_the_first_wins(
    compile_env, mode
):
    # given
    holder = holder_without_card_id()
    # when: another afetch of the same relation starts while the first one's get() is awaited
    first, second = await with_a_second_call(
        compile_env, holder, "card", [(1, 5, 5, "copy")], [(5, "one")], [(5, "two")], mode=mode
    )
    # then: never the copy; the assignment that comes first is everyone's
    assert len(first.statements) == 3
    assert first.value is second
    assert cached(holder, "card") is second
    assert cached(second, "holder") is holder


@pytest.mark.parametrize("mode", MODES)
async def test_a_key_deferred_again_during_the_relation_load_is_reloaded_with_the_relation(
    compile_env, mode
):
    # given
    holder = holder_without_card_id()
    # when: another task defers `card_id` again (no `__set__`: the cache is not cleared)
    outcome = await run_at(
        compile_env,
        holder,
        "card",
        2,
        lambda: forget(holder, "card_id"),
        [(1, 5, 5, "copy")],
        [(5, "loaded")],
        [(1, 5, 5, "copy again")],
        [(5, "again")],
        mode=mode,
    )
    # then: the copy was not put back; the key and the relation load again
    assert len(outcome.statements) == 4
    assert str(outcome.value) == "again"
    assert cached(holder, "card") is outcome.value


@pytest.mark.parametrize("mode", MODES)
async def test_an_error_exit_keeps_a_relation_another_task_cached_during_the_relation_load(
    compile_env, mode
):
    # given
    ledger = ledger_without_owner_id()
    replaced = Owner(pk=7, name="replaced")
    # when: another task caches an owner during the relation's get(), which then finds two rows
    outcome = await run_at(
        compile_env,
        ledger,
        "owner",
        2,
        lambda: cache_relation(ledger, "owner", replaced),
        COPY,
        [(7, "a"), (7, "b")],
        mode=mode,
    )
    # then: the error propagates and the copy does not overwrite that owner (Decision 8)
    assert outcome.error_type == "MultipleObjectsReturned"
    assert cached(ledger, "owner") is replaced


@pytest.mark.parametrize("mode", MODES)
async def test_the_copy_of_an_old_key_is_not_put_back_when_the_call_then_raises(compile_env, mode):
    # given
    ledger = ledger_without_owner_id()
    # when: another task re-keys the ledger during the relation's get(); the new key has no row
    outcome = await run_at(
        compile_env,
        ledger,
        "owner",
        2,
        lambda: setattr(ledger, "owner_id", 8),
        COPY,
        LOADED,
        [],
        mode=mode,
    )
    # then: the copy belongs to owner 7, not to the key the call raised for
    assert (outcome.error_type, len(outcome.statements)) == ("DoesNotExist", 3)
    assert cached(ledger, "owner") == "<missing>"


@pytest.mark.parametrize("mode", MODES)
async def test_a_refusal_after_the_key_s_write_back_puts_the_copy_back(compile_env, mode):
    # given: the writer's base manager selects for update
    ledger = locked_ledger_without_writer_id()
    # when
    outcome = await run(compile_env, ledger, "writer", [(1, 7, 7, "copy")], mode=mode)
    # then: as Django leaves it when the relation's query raises
    assert outcome.error_type == "NotImplementedError"
    assert len(outcome.statements) == 1
    assert str(cached(ledger, "writer")) == "copy"


@pytest.mark.parametrize("mode", MODES)
async def test_no_row_for_the_relation_after_its_key_raises_and_leaves_the_copy(compile_env, mode):
    # given
    ledger = ledger_without_owner_id()
    # when
    outcome = await run(compile_env, ledger, "owner", COPY, [], mode=mode)
    # then: as Django's `get()`, after the write-back that cached the copy
    assert (outcome.error_type, outcome.message) == (
        "DoesNotExist",
        "Owner matching query does not exist.",
    )
    assert str(cached(ledger, "owner")) == "copy"


async def test_a_failing_restore_is_a_note_on_the_original_error(compile_env, monkeypatch):
    # given
    failing_restore(monkeypatch)
    ledger = ledger_without_owner_id()
    # when: no relation row after the key's write-back
    outcome = await run(compile_env, ledger, "owner", COPY, [], mode=AFETCH_ONE)
    # then: Django's error, with the restore's failure attached
    assert outcome.error_type == "DoesNotExist"
    assert notes_of(outcome) == ["putting the key write-back's copy back also raised RuntimeError"]


async def test_a_base_exception_from_the_restore_propagates(compile_env, monkeypatch):
    # given: only an `Exception` becomes a note, as for `run_scopeless_core`'s `close()`
    aborting_restore(monkeypatch)
    ledger = ledger_without_owner_id()
    # when / then
    with pytest.raises(RestoreAborted) as raised:
        await run(compile_env, ledger, "owner", COPY, [], mode=AFETCH_ONE)
    # then: chained to the original error
    assert type(raised.value.__context__).__name__ == "DoesNotExist"


async def test_a_failing_restore_never_replaces_a_cancellation(compile_env, monkeypatch):
    # given
    failing_restore(monkeypatch)
    ledger = ledger_without_owner_id()
    # when
    outcome = await cancelled_during(compile_env, ledger, "owner", 2, COPY, mode=AFETCH_ONE)
    # then: cancelled during the relation's statement, after the key's
    assert outcome.cancelled
    assert len(outcome.statements) == 1


@pytest.mark.parametrize("mode", MODES)
async def test_a_load_cancelled_during_the_relation_after_its_key_leaves_the_copy(
    compile_env, mode
):
    # given
    ledger = ledger_without_owner_id()
    # when
    outcome = await cancelled_during(compile_env, ledger, "owner", 2, COPY, mode=mode)
    # then: as an interrupted Django access leaves it
    assert outcome.cancelled
    assert values_of([ledger], "owner_id") == (7,)
    assert str(cached(ledger, "owner")) == "copy"


async def test_user_code_reading_another_deferred_field_of_the_reloaded_instance_is_blocked(
    compile_env,
):
    # given: a `from_db()` that reads `extra`, which `refresh_from_db`'s instance does not load
    fussy = fussy_without_note()
    # when
    outcome, seen = await seen_while(run(compile_env, fussy, "note", [(1, "n")], mode=AFETCH_ONE))
    # then: after `super().from_db()` the mode is set; Django's FETCH_ONE would query again
    assert seen == ["FetchRaisePeers"]
    assert outcome.error_type == "FieldFetchBlocked"
    assert len(outcome.statements) == 1


# The mode reaches an instance only once constructed (Decision 1's mark): user code that loads
# lazily during the construction sees FETCH_ONE and takes Django's sync path.


@pytest.mark.parametrize(
    ("model", "values"),
    [(Watched, {"extra": "e"}), (Curious, {"extra": "e"}), (OldFussy, {"extra": "e"})],
    ids=["post-init-handler", "init-override", "deprecated-from-db"],
)
async def test_user_code_loading_a_field_while_the_reloaded_instance_is_built_sees_fetch_one(
    compile_env, model, values
):
    # given
    instance = without_note(model, **values)
    # when
    outcome, seen = await seen_while(
        run(compile_env, instance, "note", [(1, "n")], mode=AFETCH_ONE)
    )
    # then: Django's sync path, not the raising mode
    assert seen == ["FetchOne"]
    assert outcome.error_type == UNIT_SYNC_PATH_ERROR
    assert len(outcome.statements) == 1


async def test_user_code_following_a_relation_while_the_reloaded_instance_is_built_sees_fetch_one(
    compile_env,
):
    # given
    follower = without_note(Follower, owner_id=7)
    forget(follower, "owner_id")
    # when: `refresh_from_db(fields=["owner_id"])` builds an instance without `note`
    outcome, seen = await seen_while(
        run(compile_env, follower, "owner_id", [(1, 7)], mode=AFETCH_ONE)
    )
    # then
    assert seen == ["FetchOne"]
    assert outcome.error_type == UNIT_SYNC_PATH_ERROR


async def test_user_code_reading_a_field_during_an_aq_evaluation_sees_fetch_one(compile_env):
    # when: `post_init` reads `extra`, which `only("note")` defers
    outcome, seen = await seen_while(
        evaluated(compile_env, Watched.objects.only("note"), [(1, "n")])
    )
    # then
    assert seen == ["FetchOne"]
    assert outcome.error_type == UNIT_SYNC_PATH_ERROR


async def test_the_one_path_writes_nothing_back_when_the_field_appeared_during_the_await(
    compile_env,
):
    # given: no `_state.db` (the router still sends the query to the default alias, whose name the
    # write-back would copy)
    restaurant = without_db(unnamed_restaurants(6)[0])
    parent = with_cached_parent(restaurant)
    # when
    outcome = await run_while(
        compile_env,
        restaurant,
        "name",
        lambda: setattr(restaurant, "name", "meanwhile"),
        [("place-6", 6)],
        mode=AFETCH_ONE,
    )
    # then: no write-back at all (the cached parent link and the alias stay)
    assert outcome.value == "meanwhile"
    assert cached(restaurant, "place_ptr") is parent
    assert restaurant._state.db is None


# -- cancellation -----------------------------------------------------------------------------


async def test_a_cancellation_during_a_later_batch_assigns_nothing(compile_env, monkeypatch):
    # given
    batch_size_of(monkeypatch, 2)
    peers = untitled_books(4)
    # when
    outcome = await cancelled_during(compile_env, peers[0], "title", 2, title_rows(1, 2))
    # then
    assert outcome.cancelled
    assert deferred_on(peers, "title") == (True, True, True, True)


@pytest.mark.parametrize("mode", MODES)
async def test_a_field_load_cancelled_during_its_statement_changes_no_peer(compile_env, mode):
    # given: two live peers, a cached relation, and a requester with no alias (the one-path's
    # write-back would copy one)
    peers = untitled_books(2)
    without_db(peers[0])
    with_cached_author(peers[1])
    before = snapshot(peers, "title")
    # when: cancelled during the in_bulk (many-path) or the get() (one-path)
    outcome = await cancelled_during(compile_env, peers[0], "title", 1, mode=mode)
    # then
    assert outcome.cancelled
    assert snapshot(peers, "title") == before


@pytest.mark.parametrize("mode", MODES)
async def test_a_load_cancelled_during_the_nested_key_statement_changes_no_peer(compile_env, mode):
    # given
    peers = keyless_books(10, 11)
    before = snapshot(peers, "author_id")
    # when: cancelled during the key's own load, before the relation's
    outcome = await cancelled_during(compile_env, peers[0], "author", 1, mode=mode)
    # then
    assert outcome.cancelled
    assert snapshot(peers, "author_id") == before


async def test_a_cancellation_between_the_key_and_the_relation_leaves_the_key_loaded(compile_env):
    # given
    peers = keyless_books(10, 11)
    # when
    outcome = await cancelled_during(compile_env, peers[0], "author", 2, [(1, 10), (2, 11)])
    # then
    assert outcome.cancelled
    assert values_of(peers, "author_id") == (10, 11)
    assert cached(peers[0], "author") == "<missing>"


# -- nested attname loads (Decision 2) --------------------------------------------------------


async def test_a_deferred_key_is_loaded_for_every_peer_before_the_relation(compile_env):
    # given
    peers = keyless_books(10, 11)
    # when
    outcome = await run(compile_env, peers[0], "author", [(1, 10), (2, 11)], author_rows(10, 11))
    # then: the key's load with the call's mode (the in_bulk over the peers)
    assert outcome.value_pk == 10
    assert "author_id" in sql_of(outcome, 0)
    assert outcome.params[0] == (1, 2)
    assert "LIMIT" not in sql_of(outcome, 0)
    assert "catalog_author" in sql_of(outcome, 1)
    assert len(outcome.statements) == 2


async def test_a_deferred_key_is_reloaded_then_the_relation_got_on_the_one_path(compile_env):
    # given
    peers = keyless_books(10, 11)
    # when
    outcome = await run(
        compile_env, peers[0], "author", [(1, 10)], author_rows(10), mode=AFETCH_ONE
    )
    # then: the key's load with the call's mode (`refresh_from_db`'s get() of the requester)
    assert outcome.value_pk == 10
    assert deferred_on(peers, "author_id") == (False, True)
    assert outcome.params[0] == (1,)
    assert "LIMIT 21" in sql_of(outcome, 0)
    assert len(outcome.statements) == 2


async def test_a_deferred_key_of_a_peer_is_loaded_over_the_peers_still_missing_it(
    compile_env,
):
    # given
    peers = deferring(books(10, 11, 12), "author_id", 2)
    # when
    outcome = await run(compile_env, peers[0], "author", [(3, 12)], author_rows(10, 11, 12))
    # then: that peer's own load, over the peers still missing the key
    assert outcome.params[0] == (3,)
    assert outcome.value_pk == 10


async def test_an_mti_child_whose_inherited_pk_is_deferred_loads_a_reverse_one_to_one_directly(
    compile_env,
):
    # given: `id` deferred, `place_ptr_id` loaded (`only("serves_pizza")`)
    children = restaurants_without_parent_id(6, 7)
    # when: no restaurant row for either parent
    outcome = await run(compile_env, children[0], "restaurant", [])
    # then: Django's `instance_attr` reads `instance.pk`: no key load, and no refusal
    assert outcome.error_type == "RelatedObjectDoesNotExist"
    assert len(outcome.statements) == 1


async def test_a_vanished_peer_row_raises_its_does_not_exist_after_a_second_key_load(compile_env):
    # given
    peers = keyless_books(10, 11, 12)
    # when
    outcome = await run(compile_env, peers[0], "author", [(1, 10), (3, 12)], [])
    # then: no relation query; the peers were prepared before the second load
    assert (outcome.error_type, outcome.message) == (
        "DoesNotExist",
        "Book matching query does not exist.",
    )
    assert outcome.params == [(1, 2, 3), (2,)]
    assert prepared(peers) == (True, True, True)


async def test_a_deferred_to_field_is_loaded_before_the_reverse_one_to_one(compile_env):
    # given
    parents = emailless_authors(10, 11)
    # when
    outcome = await run(
        compile_env,
        parents[0],
        "passport",
        [(10, "ann@example.com"), (11, "bob@example.com")],
        [PASSPORT_ROWS[10], PASSPORT_ROWS[11]],
    )
    # then: the key's load with the call's mode (the in_bulk over the peers)
    assert outcome.value_pk == 1
    assert "email" in sql_of(outcome, 0)
    assert outcome.params[0] == (10, 11)
    assert "LIMIT" not in sql_of(outcome, 0)
    assert len(outcome.statements) == 2


async def test_a_deferred_to_field_is_reloaded_then_the_reverse_one_to_one_got_on_the_one_path(
    compile_env,
):
    # given
    parents = emailless_authors(10, 11)
    # when
    outcome = await run(
        compile_env,
        parents[0],
        "passport",
        [(10, "ann@example.com")],
        [PASSPORT_ROWS[10]],
        mode=AFETCH_ONE,
    )
    # then: the key's load with the call's mode (`refresh_from_db`'s get() of the requester)
    assert outcome.value_pk == 1
    assert deferred_on(parents, "email") == (False, True)
    assert outcome.params[0] == (10,)
    assert "LIMIT 21" in sql_of(outcome, 0)


async def test_a_requester_outside_its_peers_never_loads_its_deferred_to_field(compile_env):
    # given: Django reads only the peers' emails, then raises on the requester's empty cache
    requester, _peers = outside_its_own_peers_with_email_deferred()
    # when
    outcome = await run(compile_env, requester, "passport", [PASSPORT_ROWS[11]])
    # then
    assert outcome.error_type == "KeyError"
    assert len(outcome.statements) == 1
    assert deferred_on([requester], "email") == (True,)


@pytest.mark.parametrize(
    ("mode", "rows"),
    [(AFETCH_PEERS, [(1, 7), (2, 7)]), (AFETCH_ONE, [(1, 7)])],
    ids=MODE_IDS,
)
async def test_a_select_for_update_base_manager_is_refused_after_the_nested_key_load(
    compile_env, mode, rows
):
    # given
    peers = deferring(drafts(2), "locked_id", 0, 1)
    # when
    outcome = await run(compile_env, peers[0], "locked", rows, mode=mode)
    # then: as Django, which loads the key, then refuses the relation's query
    assert outcome.error_type == "NotImplementedError"
    assert "select_for_update" in outcome.message
    assert len(outcome.statements) == 1


PREFETCHING_PATHS = pytest.mark.parametrize(
    ("mode", "count"),
    [(AFETCH_PEERS, 2), (AFETCH_PEERS, 1), (AFETCH_ONE, 2)],
    ids=["many-path", "peers-alone", "one"],
)


@PREFETCHING_PATHS
async def test_a_forward_relation_runs_the_prefetch_lookups_of_its_base_manager(
    compile_env, related_managers, mode, count
):
    # given: doodles of sketchbook 1, whose base manager prefetches its sketches
    peers, name = prefetching_peers("forward", count)
    # when
    outcome = await run(compile_env, peers[0], name, [(1, "b1")], [(5, 1), (6, 1)], mode=mode)
    # then: the sketchbook, then its sketches
    assert prefetched_rows(outcome.value, "sketches") == [5, 6]
    assert len(outcome.statements) == 2


async def test_a_reverse_one_to_one_runs_the_lookups_of_its_base_manager_before_the_back_pointers(
    compile_env, related_managers
):
    # given: covers whose base manager prefetches their book, whose own prefetches its sketches
    peers, name = prefetching_peers("reverse", 2)
    # when: the covers, their books, the sketches, as Django's `get_prefetch_querysets` runs them
    outcome = await run(
        compile_env, peers[0], name, [(4, 1), (7, 2)], [(1, "b1"), (2, "b2")], [(5, 1)]
    )
    # then: the back pointers replace the books loaded
    assert outcome.value.pk == 4
    assert cached(outcome.value, "book") is peers[0]
    assert len(outcome.statements) == 3


async def test_a_lone_reverse_one_to_one_runs_the_lookups_before_its_back_pointer_is_set(
    compile_env, related_managers
):
    # given
    peers, name = prefetching_peers("reverse", 1)
    # when: the cover, its book, the book's own lookup (the sketches), as Django's `get()` runs them
    outcome = await run(compile_env, peers[0], name, [(4, 1)], [(1, "b1")], [(5, 1)])
    # then: the back pointer replaces the book loaded
    assert outcome.value.pk == 4
    assert cached(outcome.value, "book") is peers[0]
    assert len(outcome.statements) == 3


@pytest.mark.parametrize(
    ("mode", "count", "keys"),
    [
        (AFETCH_PEERS, 2, [(1, 1), (2, 1)]),
        (AFETCH_PEERS, 1, [(1, 1)]),
        (AFETCH_ONE, 2, [(1, 1)]),
    ],
    ids=["many-path", "peers-alone", "one"],
)
async def test_the_nested_key_load_comes_before_the_lookups_of_the_base_manager(
    compile_env, related_managers, mode, count, keys
):
    # given
    peers = doodles(count, *range(count))
    # when
    outcome = await run(compile_env, peers[0], "book", keys, [(1, "b1")], [(5, 1)], mode=mode)
    # then: the key, the sketchbook, its sketches
    assert prefetched_rows(outcome.value, "sketches") == [5]
    assert len(outcome.statements) == 3


async def test_an_mti_parent_built_from_columns_is_not_refused_for_a_prefetching_manager(
    compile_env,
):
    # given
    shop = prefetched_shop()
    # when
    outcome = await run(compile_env, shop, "prefetchedplace_ptr", mode=AFETCH_ONE)
    # then: no query, so nothing to refuse
    assert type(outcome.value).__name__ == "PrefetchedPlace"
    assert cached(shop, "prefetchedplace_ptr") is outcome.value
    assert outcome.statements == []


# -- descriptors and refusals -----------------------------------------------------------------


async def test_a_loaded_file_field_is_returned_wrapped_as_attribute_access_does(compile_env):
    # when
    outcome = await run(compile_env, loaded_sheet(), "doc")
    # then
    assert is_field_file(outcome.value)
    assert outcome.statements == []


@pytest.mark.parametrize(
    ("mode", "rows"),
    [
        (AFETCH_PEERS, [(1, "sheets/1.txt"), (2, "sheets/2.txt")]),  # values_list("pk", "doc")
        (AFETCH_ONE, [(1, "sheets/1.txt")]),  # only("doc"): id, doc; written back through setattr
    ],
    ids=MODE_IDS,
)
async def test_a_file_field_value_is_wrapped_after_its_load(compile_env, mode, rows):
    # given
    peers = sheets(1, 2)
    # when
    outcome = await run(compile_env, peers[0], "doc", rows, mode=mode)
    # then
    assert is_field_file(outcome.value)
    assert outcome.value.name == "sheets/1.txt"


@pytest.mark.parametrize("mode", MODES)
async def test_a_loaded_image_field_with_dimension_fields_is_read_without_a_statement(
    compile_env, mode
):
    # when: nothing to load, so nothing to refuse
    outcome = await run(compile_env, loaded_photo(), "image", mode=mode)
    # then
    assert is_field_file(outcome.value)
    assert outcome.statements == []


@pytest.mark.parametrize("mode", MODES)
async def test_an_image_field_with_dimension_fields_is_refused_before_any_statement(
    compile_env, mode
):
    # given: two live peers (the many-path under AFETCH_PEERS)
    peers = photos(2)
    assert live_peer_count(peers[0]) == 2
    # when
    outcome = await run(compile_env, peers[0], "image", mode=mode)
    # then
    assert outcome.error_type == "NotImplementedError"
    assert (
        "afetch() of Photo.image, an ImageField with width_field / height_field" in outcome.message
    )
    assert outcome.statements == []


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("model", [WidthPhoto, HeightPhoto], ids=["width-only", "height-only"])
async def test_an_image_field_with_one_dimension_field_is_refused(compile_env, model, mode):
    # given: two live peers (the many-path under AFETCH_PEERS)
    peers = image_peers(model, 2)
    assert live_peer_count(peers[0]) == 2
    # when
    outcome = await run(compile_env, peers[0], "image", mode=mode)
    # then
    assert outcome.error_type == "NotImplementedError"
    assert f"afetch() of {model.__name__}.image" in outcome.message
    assert outcome.statements == []


@pytest.mark.parametrize(
    ("mode", "rows"),
    [
        (AFETCH_PEERS, [(1, "p1.png"), (2, "p2.png")]),  # values_list("pk", "image")
        (AFETCH_ONE, [(1, "p1.png")]),  # only("image"): id, image
    ],
    ids=MODE_IDS,
)
async def test_an_image_field_without_dimension_fields_is_loaded(compile_env, mode, rows):
    # given
    peers = image_peers(PlainPhoto, 2)
    # when
    outcome = await run(compile_env, peers[0], "image", rows, mode=mode)
    # then
    assert is_field_file(outcome.value)
    assert outcome.value.name == "p1.png"


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("name", "method"),
    [("one", "fetch_one"), ("many", "fetch_many"), ("chain", "_check_parent_chain")],
)
async def test_a_field_descriptor_overriding_a_ported_method_is_refused(
    compile_env, mode, name, method
):
    # given: two live peers (the many-path under AFETCH_PEERS)
    peers = pads(2, name)
    assert live_peer_count(peers[0]) == 2
    # when
    outcome = await run(compile_env, peers[0], name, mode=mode)
    # then
    assert outcome.error_type == "NotImplementedError"
    assert method in outcome.message
    assert outcome.statements == []


@pytest.mark.parametrize("mode", MODES)
async def test_a_key_descriptor_overriding_a_ported_method_is_refused_at_the_nested_load(
    compile_env, mode
):
    # given: two live peers (the many-path under AFETCH_PEERS)
    peers = pads(2, "writer_id")
    assert live_peer_count(peers[0]) == 2
    # when
    outcome = await run(compile_env, peers[0], "writer", mode=mode)
    # then: the key's own refusal (not the prefetch core's deferred-key backstop)
    assert outcome.error_type == "NotImplementedError"
    assert "OverridingKeyAttribute overrides fetch_one" in outcome.message
    assert outcome.statements == []


@pytest.mark.parametrize("mode", MODES)
async def test_a_nested_load_through_a_key_descriptor_that_is_no_deferred_attribute_is_refused(
    compile_env, mode
):
    # given
    peers = pads(2, "memo_writer_id")
    # when
    outcome = await run(compile_env, peers[0], "memo_writer", mode=mode)
    # then: named after the relation asked for
    assert outcome.error_type == "NotImplementedError"
    assert "asyncopation cannot load Pad.memo_writer:" in outcome.message
    assert "'memo_writer_id'" in outcome.message
    assert outcome.statements == []


async def test_a_peer_only_key_through_a_descriptor_that_is_no_deferred_attribute_is_refused(
    compile_env,
):
    # given: the requester's key loaded, a peer's deferred
    peers = pads(2)
    forget(peers[1], "memo_writer_id")
    # when: the many-path's nested load of the peer's key
    outcome = await run(compile_env, peers[0], "memo_writer")
    # then
    assert outcome.error_type == "NotImplementedError"
    assert "asyncopation cannot load Pad.memo_writer:" in outcome.message
    assert outcome.statements == []


@pytest.mark.parametrize("mode", MODES)
async def test_a_to_field_through_a_descriptor_that_is_no_deferred_attribute_is_refused(
    compile_env, mode
):
    # given: `BadgeHolder.badge` filters on `Badge.code`, deferred
    peers = badges_without_code(2)
    # when
    outcome = await run(compile_env, peers[0], "holder", mode=mode)
    # then
    assert outcome.error_type == "NotImplementedError"
    assert "asyncopation cannot load Badge.holder:" in outcome.message
    assert outcome.statements == []


@pytest.mark.parametrize(
    ("mode", "rows", "value", "written"),
    [
        (AFETCH_PEERS, [(1, "d"), (2, "e")], "D!", ("d!", "e!")),
        # Django's write-back reads the reloaded instance (`__get__`: "D!") and writes it back
        # through `__set__` again
        (AFETCH_ONE, [(1, "d")], "D!!", ("D!!", "<deferred>")),
    ],
    ids=MODE_IDS,
)
async def test_a_field_descriptor_s_own_get_and_set_are_honoured(
    compile_env, mode, rows, value, written
):
    # given
    peers = pads(2, "shout")
    # when
    outcome = await run(compile_env, peers[0], "shout", rows, mode=mode)
    # then: written through `__set__`, read through `__get__`
    assert outcome.value == value
    assert values_of(peers, "shout") == written


@pytest.mark.parametrize("mode", MODES)
async def test_a_select_for_update_base_manager_is_refused_on_both_field_paths(compile_env, mode):
    # given: two live peers (the many-path under AFETCH_PEERS)
    peers = locked_writers(2)
    assert live_peer_count(peers[0]) == 2
    # when
    outcome = await run(compile_env, peers[0], "name", mode=mode)
    # then: the field paths' own refusal, not the get() core's
    assert outcome.error_type == "NotImplementedError"
    assert "asyncopation cannot load LockedWriter.name" in outcome.message
    assert "select_for_update" in outcome.message
    assert outcome.statements == []


async def test_a_field_loads_through_a_base_manager_with_its_own_prefetch_lookups(compile_env):
    # given: two live peers
    peers = sketchbooks(2)
    # when: the flat rows of the many-path have nothing to prefetch for, as in Django
    outcome = await run(compile_env, peers[0], "title", [(1, "one"), (2, "two")])
    # then
    assert (outcome.value, peers[1].title) == ("one", "two")
    assert len(outcome.statements) == 1


async def test_a_field_of_one_instance_runs_the_prefetch_lookups_of_its_base_manager(
    compile_env, related_managers
):
    # given
    peers = sketchbooks(2)
    # when
    outcome = await run(compile_env, peers[0], "title", [(1, "one")], [(5, 1)], mode=AFETCH_ONE)
    # then: `refresh_from_db` evaluates that manager's QuerySet, lookups included, as in Django
    assert outcome.value == "one"
    assert len(outcome.statements) == 2

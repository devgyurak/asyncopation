"""`afetch()` of deferred fields and the nested attname loads over recording drivers (ADR-0010
Decisions 2, 4 and 8; no database): the requests of both field paths and the batches, the paths
answered without a statement, values another task writes and pks it changes during the await,
cancellation, the keys a relation loads first, and the refusals."""

import pytest

from asyncopation import AFETCH_ONE, AFETCH_PEERS
from tests.support.afetch_fields import (
    author_rows,
    batch_size_of,
    cancelled_during,
    deferred_on,
    emailless_authors,
    fetch_many_requests,
    fetch_one_requests,
    fussy_without_note,
    is_field_file,
    keyless_books,
    ledger_without_owner_id,
    loaded_photo,
    loaded_sheet,
    locked_writers,
    mode_and_peers,
    outside_its_own_peers_with_email_deferred,
    pads,
    photos,
    refreshed_book,
    restaurants_without_parent_id,
    run,
    run_on,
    run_while,
    sheets,
    sketchbooks,
    title_rows,
    two_parents_without_second_link,
    unnamed_restaurants,
    unsaved,
    untitled_books,
    values_of,
    with_a_duplicate,
    with_cached_author,
    with_cached_parent,
    with_prefetched_entry,
    without_db,
)
from tests.support.afetch_unit import books, cached, deferring, drafts, prepared, sql_of
from tests.support.engine.scopeless import OTHER

MODES = [AFETCH_PEERS, AFETCH_ONE]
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
    ("mode", "rows"), [(AFETCH_PEERS, title_rows(1, 2)), (AFETCH_ONE, title_rows(1))]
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
    ("mode", "rows"), [(AFETCH_PEERS, title_rows(1, 2)), (AFETCH_ONE, title_rows(1))]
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


async def test_user_code_reading_another_deferred_field_of_the_reloaded_instance_is_blocked(
    compile_env,
):
    # given: a `from_db()` that reads `extra`, which `refresh_from_db`'s instance does not load
    fussy = fussy_without_note()
    # when
    outcome = await run(compile_env, fussy, "note", [(1, "n")], mode=AFETCH_ONE)
    # then: where Django's FETCH_ONE would query again, synchronously
    assert outcome.error_type == "FieldFetchBlocked"
    assert len(outcome.statements) == 1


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
    # then
    assert outcome.value_pk == 10
    assert "author_id" in sql_of(outcome, 0)
    assert "catalog_author" in sql_of(outcome, 1)
    assert len(outcome.statements) == 2


async def test_a_deferred_key_is_reloaded_then_the_relation_got_on_the_one_path(compile_env):
    # given
    peers = keyless_books(10, 11)
    # when
    outcome = await run(
        compile_env, peers[0], "author", [(1, 10)], author_rows(10), mode=AFETCH_ONE
    )
    # then
    assert outcome.value_pk == 10
    assert deferred_on(peers, "author_id") == (False, True)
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
    # then
    assert outcome.value_pk == 1
    assert "email" in sql_of(outcome, 0)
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
    # then
    assert outcome.value_pk == 1
    assert deferred_on(parents, "email") == (False, True)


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
    ("mode", "rows"), [(AFETCH_PEERS, [(1, 7), (2, 7)]), (AFETCH_ONE, [(1, 7)])]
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
    # when
    outcome = await run(compile_env, photos(2)[0], "image", mode=mode)
    # then
    assert outcome.error_type == "NotImplementedError"
    assert "width_field" in outcome.message
    assert outcome.statements == []


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("name", "method"),
    [("one", "fetch_one"), ("many", "fetch_many"), ("chain", "_check_parent_chain")],
)
async def test_a_field_descriptor_overriding_a_ported_method_is_refused(
    compile_env, mode, name, method
):
    # given
    peers = pads(2, name)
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
    # given
    peers = pads(2, "writer_id")
    # when
    outcome = await run(compile_env, peers[0], "writer", mode=mode)
    # then: the key's own refusal (not the prefetch core's deferred-key backstop)
    assert outcome.error_type == "NotImplementedError"
    assert "OverridingKeyAttribute overrides fetch_one" in outcome.message
    assert outcome.statements == []


@pytest.mark.parametrize(
    ("mode", "rows", "value", "written"),
    [
        (AFETCH_PEERS, [(1, "d"), (2, "e")], "D!", ("d!", "e!")),
        # Django's write-back reads the reloaded instance (`__get__`: "D!") and writes it back
        # through `__set__` again
        (AFETCH_ONE, [(1, "d")], "D!!", ("D!!", "<deferred>")),
    ],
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
    # when
    outcome = await run(compile_env, locked_writers(2)[0], "name", mode=mode)
    # then
    assert outcome.error_type == "NotImplementedError"
    assert "select_for_update" in outcome.message
    assert outcome.statements == []


@pytest.mark.parametrize("mode", MODES)
async def test_a_base_manager_with_its_own_prefetch_lookups_is_refused_on_both_field_paths(
    compile_env, mode
):
    # when
    outcome = await run(compile_env, sketchbooks(2)[0], "title", mode=mode)
    # then
    assert outcome.error_type == "NotImplementedError"
    assert "prefetch_related" in outcome.message
    assert outcome.statements == []

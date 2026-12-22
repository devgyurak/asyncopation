"""``prefetch_related`` over recording drivers (#17; no database): what ``alist()`` publishes, the
loads of deferred keys, the fetch modes, ``InScope`` and the refusals."""

import pytest

from tests.support.engine.prefetching import (
    Gathered,
    KeyLoad,
    Published,
    ScopeCall,
    afetch_cancelled_in_an_added_lookup,
    afetch_whose_added_lookup_locks,
    alist_cancelled_in_its_prefetch,
    alist_of_a_filled_cache,
    alist_whose_prefetch_fails,
    alist_with_a_deferred_key_behind_a_lock,
    books_cancelled_in_flight,
    call_in_scope,
    failing_call_in_scope,
    generic_relation_without_its_content_type,
    prefetch_of_a_book_rekeyed_in_its_key_load,
    prefetch_that_selects_for_update,
    prefetch_through,
    prefetch_with_deferred_keys,
    prefetched_book_modes,
    second_reader_of_a_filled_cache,
    two_gathered_alists,
)


async def test_a_failed_prefetch_leaves_the_queryset_unevaluated(compile_env):
    # when
    state, author_pks = await alist_whose_prefetch_fails(compile_env)
    # then: nothing is published, so the next `alist()` starts again and succeeds
    assert state == Published("RuntimeError", False, False, False, 2)
    assert author_pks == [10, 11, 10]


async def test_a_prefetch_cancelled_in_flight_leaves_the_queryset_unevaluated(compile_env):
    # when
    state = await alist_cancelled_in_its_prefetch(compile_env)
    # then
    assert state == Published(None, True, False, False, 2)


async def test_a_filled_cache_gets_the_lookups_that_have_not_run_once(compile_env):
    # when
    author_pks, same_rows, statements = await alist_of_a_filled_cache(compile_env)
    # then
    assert (author_pks, same_rows, statements) == ([10, 11, 10], True, 1)


async def test_a_reader_of_a_filled_cache_never_returns_before_every_level_is_loaded(compile_env):
    # when: the first reader's second level is still in flight
    complete, same_authors = await second_reader_of_a_filled_cache(compile_env)
    # then
    assert complete is True
    assert same_authors is True


async def test_two_gathered_alists_share_their_prefetched_rows(compile_env):
    # when
    outcome = await two_gathered_alists(compile_env)
    # then
    assert outcome == Gathered(True, [[10, 11, 10], [10, 11, 10]])


async def test_a_prefetch_queryset_loads_its_objects_in_the_raising_mode(
    compile_env, related_managers
):
    # when
    modes, shared_peers = await prefetched_book_modes(compile_env)
    # then: its own FETCH_ONE would query on a later attribute access
    assert modes == {"FetchRaisePeers"}
    assert shared_peers is True


async def test_deferred_keys_are_loaded_with_one_query_for_every_instance(compile_env):
    # when
    outcome = await prefetch_with_deferred_keys(compile_env, (1, 10), (2, 11), (3, 10))
    # then
    assert outcome == KeyLoad(None, [10, 11, 10], [(1, 2, 3), (10, 11)])


@pytest.mark.parametrize(
    ("index", "author_pks", "second_load"),
    [
        pytest.param(0, [11, 11, 10], (99,), id="first"),
        pytest.param(1, [10, 11, 10], (99,), id="second"),
    ],
)
async def test_a_book_rekeyed_while_its_deferred_key_loads_is_loaded_again(
    compile_env, index, author_pks, second_load
):
    # when
    outcome = await prefetch_of_a_book_rekeyed_in_its_key_load(compile_env, index)
    # then: its new row, never a `DoesNotExist` for the old one
    assert (outcome.error, outcome.author_pks) == (None, author_pks)
    assert outcome.params[:2] == [(1, 2, 3), second_load]


async def test_a_deferred_key_whose_row_is_gone_raises_does_not_exist(compile_env):
    # when: no row for book 2
    outcome = await prefetch_with_deferred_keys(compile_env, (1, 10), (3, 10))
    # then: Django's error for the first instance it cannot read, nothing assigned
    assert outcome == KeyLoad("DoesNotExist", [None, None, None], [(1, 2, 3), (2,)])


async def test_a_many_valued_prefetch_cancelled_in_flight_assigns_nothing(compile_env):
    # when
    caches = await books_cancelled_in_flight(compile_env)
    # then: only the empty caches of the preparation loop
    assert caches == [{}, {}]


@pytest.mark.parametrize(
    ("kind", "reason"),
    [("overriding", "overrides __get__"), ("own", "has its own get_prefetch_querysets()")],
)
async def test_a_prefetcher_that_is_not_djangos_own_is_refused(compile_env, kind, reason):
    # when
    error, message, statements = await prefetch_through(compile_env, kind)
    # then: before the level's query
    assert (error, statements) == ("NotImplementedError", 0)
    assert reason in message


async def test_a_prefetch_that_selects_for_update_needs_a_block_as_in_django(
    compile_env, related_managers
):
    # when
    outcome = await prefetch_that_selects_for_update(compile_env)
    # then
    assert outcome == ("TransactionManagementError", 0)


@pytest.mark.parametrize(
    ("mode", "crate"), [("peers", "crate 5"), ("one", "<missing>")], ids=["peers", "one"]
)
async def test_an_afetch_cancelled_in_a_lookup_its_base_manager_adds_keeps_the_levels_done(
    compile_env, mode, crate
):
    # when
    outcome = await afetch_cancelled_in_an_added_lookup(compile_env, mode)
    # then: the many-path has assigned the relation, the one-path is still in its `get()`
    assert outcome == (True, crate, "<missing>")


@pytest.mark.parametrize("mode", ["peers", "one"])
async def test_an_added_lookup_that_selects_for_update_needs_a_block_on_both_paths(
    compile_env, mode
):
    # when
    outcome = await afetch_whose_added_lookup_locks(compile_env, mode)
    # then: the outcome does not depend on the number of live peers
    assert outcome == ("TransactionManagementError", 1)


async def test_a_deferred_key_behind_a_locking_base_manager_is_refused(compile_env):
    # when
    error, message, statements = await alist_with_a_deferred_key_behind_a_lock(compile_env)
    # then
    assert (error, statements) == ("NotImplementedError", 1)
    assert "asyncopation cannot load LockedParcel.depot_id" in message


async def test_a_generic_relation_without_its_content_type_row_raises(
    compile_env, related_managers
):
    # when: Django's `get_or_create` would write the row
    outcome = await generic_relation_without_its_content_type(compile_env)
    # then
    assert outcome == ("DoesNotExist", 1)


async def test_an_in_scope_call_sees_the_compile_only_wrapper_as_the_connection(compile_env):
    # when
    outcome = await call_in_scope(compile_env, lambda wrapper: wrapper.vendor)
    # then
    assert outcome == ScopeCall("postgresql", sees_the_wrapper=True, opened_first=True)


async def test_an_error_of_an_in_scope_call_is_thrown_into_the_core(compile_env):
    # when
    caught = await failing_call_in_scope(compile_env)
    # then
    assert caught == "in scope"

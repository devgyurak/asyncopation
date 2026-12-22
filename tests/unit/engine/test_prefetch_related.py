"""``prefetch_related`` over recording drivers (#17; no database): what ``alist()`` publishes, the
loads of deferred keys, the fetch modes, ``InScope`` and the refusals."""

from tests.support.engine.prefetching import (
    Gathered,
    KeyLoad,
    Published,
    ScopeCall,
    alist_cancelled_in_its_prefetch,
    alist_of_a_filled_cache,
    alist_whose_prefetch_fails,
    books_cancelled_in_flight,
    call_in_scope,
    failing_call_in_scope,
    prefetch_through_an_overriding_descriptor,
    prefetch_with_deferred_keys,
    prefetched_book_modes,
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


async def test_a_descriptor_that_builds_its_own_manager_is_refused(compile_env):
    # when
    error, message, statements = await prefetch_through_an_overriding_descriptor(compile_env)
    # then
    assert (error, statements) == ("NotImplementedError", 0)
    assert "overrides __get__" in message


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

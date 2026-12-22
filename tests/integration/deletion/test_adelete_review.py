"""`aq(qs).adelete()` on the live database for the #94 review (ADR-0013 Decisions 1, 5 and 10):
signals only to connected receivers (one model only, a receiver connected during the delete, no
`Signal.asend` call without receivers), a base manager with `prefetch_related`, the objects of a
`ProtectedError` / `RestrictedError` loaded whole, a reused wrapper over a filled cache staying in
`FETCH_RAISE_PEERS`, a raising receiver in autocommit beside Django, SET_DEFAULT with a callable
default, and gathered or cancelled deletes."""

import pytest

from asyncopation import ConcurrentQueryError
from harness.catalog.models import HUB_FALLBACK_SET, Hub, Spoke
from harness.seed import EXPECTED_COUNTS
from tests.support.deletion.live import (
    ERRORS,
    Receivers,
    alist_after_adelete_of_a_filled_cache,
    alist_of_another_wrapper_after_adelete,
    asend_calls,
    cancelled_inside_a_user_block,
    column,
    compare,
    compare_with_a_callable_default,
    compare_with_a_prefetching_base_manager,
    compare_with_a_raising_receiver,
    django_error_objects_deferred,
    error_objects_read_after_the_error,
    gathered_in_a_block,
    gathered_in_autocommit,
    signalled_senders,
)

SPOKES_ONLY = Receivers(senders=(Spoke,))
SPOKES_CONNECTED_BY_THE_HUB = Receivers(senders=(Hub,), late_senders=(Spoke,))


# --------------------------------------------------------------------------- signals (M3)
@pytest.mark.parametrize("name", ["hub-2", "hubs-2-to-5", "rims"])
async def test_adelete_without_receivers_never_calls_signal_asend(delete_env, name):
    # when
    calls = await asend_calls(name)
    # then
    assert calls == 0


async def test_adelete_calls_signal_asend_only_for_the_model_that_has_receivers(delete_env):
    # when: hub-2's hub and 3 spokes; receivers for Spoke only
    calls = await asend_calls("hub-2", SPOKES_ONLY)
    # then: pre_delete and post_delete of the 3 spokes
    assert calls == 6


@pytest.mark.parametrize("name", ["hub-2", "hubs-2-to-5", "categories-collected-twice"])
async def test_adelete_with_receivers_for_one_model_sends_django_s_signals(delete_env, name):
    # when
    pair = await compare(name, receivers=SPOKES_ONLY)
    # then
    assert pair.ours.calls == pair.django.calls
    assert (pair.ours.result, pair.ours.rows) == (pair.django.result, pair.django.rows)


async def test_adelete_with_receivers_for_spokes_signals_only_spokes(delete_env):
    # when
    pair = await compare("hub-2", receivers=SPOKES_ONLY)
    # then: not vacuous
    assert signalled_senders(pair.ours) == {"catalog.Spoke"}


async def test_adelete_signals_receivers_a_receiver_connected_during_the_delete(delete_env):
    # when: the hub's first pre_delete connects the spokes' receivers
    pair = await compare("hub-2", receivers=SPOKES_CONNECTED_BY_THE_HUB)
    # then: as Signal.asend / send check per call
    assert pair.ours.calls == pair.django.calls
    assert signalled_senders(pair.ours) == {"catalog.Hub", "catalog.Spoke"}


# --------------------------------------------------------------------------- base manager (m9)
async def test_adelete_through_a_prefetching_base_manager_matches_django(delete_env):
    # when: Spoke._base_manager adds prefetch_related("rims")
    pair = await compare_with_a_prefetching_base_manager("hub-2")
    # then: the lookups are dropped, not refused
    assert pair.ours.error is None
    assert (pair.ours.result, pair.ours.rows) == (pair.django.result, pair.django.rows)


# --------------------------------------------------------------------------- error objects (m10)
@pytest.mark.parametrize("name", ERRORS)
async def test_the_objects_of_a_delete_error_are_loaded_whole(delete_env, name):
    # when: the ProtectedError / RestrictedError is caught and its objects are read
    outcome = await error_objects_read_after_the_error(name)
    # then
    assert outcome.count > 0
    assert outcome.deferred == set()


@pytest.mark.parametrize("name", ERRORS)
async def test_django_defers_the_objects_of_its_delete_error(delete_env, name):
    # when: GuardNote / SongNote reference the guards / songs, so Django keeps only their `id`
    deferred = await django_error_objects_deferred(name)
    # then: the two tests around this one compare with a deferral Django really makes
    assert deferred != set()


@pytest.mark.parametrize("name", ERRORS)
async def test_reading_the_objects_of_a_delete_error_runs_no_query(delete_env, name):
    # when
    outcome = await error_objects_read_after_the_error(name)
    # then: str() and every concrete field, no FieldFetchBlocked, no statement
    assert outcome.read_errors == []
    assert outcome.statements == 0


# --------------------------------------------------------------------------- reused cache (m11)
@pytest.mark.parametrize("kind", ["evaluated", "prefetched"])
async def test_alist_after_adelete_of_a_filled_cache_raises_on_lazy_access(delete_env, kind):
    # when: the wrapper's QuerySet was evaluated synchronously before adelete()
    outcome = await alist_after_adelete_of_a_filled_cache(kind)
    # then: the new row, read again (not the deleted one from the cache); FETCH_RAISE_PEERS,
    # never a synchronous query
    assert outcome.labels == ["f-new"]
    assert outcome.lazy_error == "FieldFetchBlocked"


async def test_another_wrapper_over_the_same_queryset_reads_in_the_caller_s_fetch_mode(delete_env):
    # when: a second wrapper over the QuerySet object the first one's adelete() emptied
    outcome = await alist_of_another_wrapper_after_adelete()
    # then: documented limit (ADR-0013 Decision 10): the rows are read again (Django's), but in
    # the caller's fetch mode, so a lazy access is Django's sync query, refused on the event loop
    assert outcome.labels == ["f-new"]
    assert outcome.lazy_error == "SynchronousOnlyOperation"


# --------------------------------------------------------------------------- raising receiver (m18)
@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("point", ["pre_delete", "post_delete"])
async def test_a_raising_receiver_in_autocommit_raises_django_s_error(delete_env, point, kind):
    # when
    pair = await compare_with_a_raising_receiver("hub-2", point, kind)
    # then
    assert pair.django.error is not None
    assert pair.ours.error == pair.django.error


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("point", ["pre_delete", "post_delete"])
async def test_a_raising_receiver_in_autocommit_leaves_the_rows(delete_env, point, kind):
    # when: at post_delete, after the hub's DELETE ran in the delete's own block
    pair = await compare_with_a_raising_receiver("hub-2", point, kind)
    # then: that block rolled back on both sides
    assert pair.ours.rows == pair.django.rows == pair.seed


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("point", ["pre_delete", "post_delete"])
async def test_a_raising_receiver_in_autocommit_stops_the_signals_where_django_does(
    delete_env, point, kind
):
    # when
    pair = await compare_with_a_raising_receiver("hub-2", point, kind)
    # then
    assert len(pair.django.calls) > 0
    assert pair.ours.calls == pair.django.calls


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("point", ["pre_delete", "post_delete"])
async def test_a_raising_receiver_in_autocommit_keeps_the_instances_pks(delete_env, point, kind):
    # when
    pair = await compare_with_a_raising_receiver("hub-2", point, kind)
    # then
    assert pair.ours.pks_after == pair.django.pks_after
    assert None not in pair.ours.pks_after


# --------------------------------------------------------------------------- SET_DEFAULT (m26)
async def test_adelete_sets_the_value_of_a_callable_default_as_django_does(delete_env):
    # when: Fallback.defaulted's default is `lambda: HUB_FALLBACK_SET`
    pair = await compare_with_a_callable_default("hub-2", HUB_FALLBACK_SET)
    # then: f-1 (defaulted to hub-2) now references HUB_FALLBACK_SET, not the static default
    assert pair.ours.error is None
    assert pair.ours.rows == pair.django.rows
    assert HUB_FALLBACK_SET in column(pair.ours.rows, "catalog.Fallback", 2)


# --------------------------------------------------------------------------- gather and cancel (m27)
async def test_gathered_adeletes_in_autocommit_return_django_s_counts(delete_env):
    # when
    outcome = await gathered_in_autocommit()
    # then
    assert outcome.our_results == outcome.django_results


async def test_gathered_adeletes_in_autocommit_leave_django_s_rows(delete_env):
    # when
    outcome = await gathered_in_autocommit()
    # then
    assert outcome.our_rows == outcome.django_rows


async def test_gathered_adeletes_in_a_block_get_concurrent_query_error(delete_env):
    # when
    gathered = await gathered_in_a_block()
    # then
    assert gathered.errors == [ConcurrentQueryError.__name__] * 2


async def test_gathered_adeletes_never_mark_the_parent_s_block(delete_env):
    # when
    gathered = await gathered_in_a_block()
    # then: the parent goes on and commits; nothing was written
    assert gathered.needs_rollback is False
    assert gathered.later_count == EXPECTED_COUNTS["Rim"]
    assert gathered.exit_error is None
    assert gathered.rows_unchanged is True


async def test_a_cancelled_adelete_inside_a_user_block_propagates_the_cancellation(delete_env):
    # when
    outcome = await cancelled_inside_a_user_block()
    # then
    assert outcome.reached is True
    assert outcome.cancelled is True


async def test_a_cancelled_adelete_inside_a_user_block_rolls_the_user_s_block_back(delete_env):
    # when: the user's block had deleted the loose rows before
    outcome = await cancelled_inside_a_user_block()
    # then
    assert outcome.user_write_ran is True
    assert outcome.rows_unchanged is True


async def test_a_cancelled_adelete_inside_a_user_block_returns_the_pool_to_its_baseline(
    delete_env,
):
    # when
    outcome = await cancelled_inside_a_user_block()
    # then
    assert outcome.reached is True
    assert outcome.pool_after == outcome.pool_before

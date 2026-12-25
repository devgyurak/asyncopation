"""`aq(qs).adelete()` gives Django's `qs.delete()` answer on the live database (ADR-0013
Validation): the result (total and per-model counts, in Django's order), the rows every on_delete
table keeps (CASCADE, nullable CASCADE, PROTECT, RESTRICT and its diamond, SET_NULL, SET_DEFAULT,
SET(value), DO_NOTHING, the DB_* handlers, an MTI parent), `ProtectedError` / `RestrictedError`
with Django's message and objects, the model signals with their arguments, the pks of the deleted
instances and the statements (verb and table, one by one), in autocommit and inside
`async_atomic`."""

import pytest
from hypothesis import given, settings

from harness.catalog.models import DB_HUB_FALLBACK
from tests.support.backends import PGCATALOG_ONLY
from tests.support.deletion.live import (
    CASE_NAMES,
    CASE_PARAMS,
    CHANGING,
    COUNTED_PARAMS,
    ERRORS,
    MANAGER_KINDS,
    POST_INIT_READERS,
    autocommit_counts,
    build_spec,
    compare,
    compare_build,
    compare_with_post_init_reader,
    deferred_fields_seen,
    manager_all_deletes,
    origin_identity,
    result_labels,
    signalled_senders,
    spec_receivers,
)
from tests.support.strategies import DeletionSpec, deletion_specs


# --------------------------------------------------------------------------- results and rows
@pytest.mark.parametrize(("name", "receivers"), CASE_PARAMS)
async def test_adelete_returns_django_s_counts(delete_env, name, receivers):
    # when
    pair = await compare(name, receivers=receivers)
    # then
    assert pair.ours.result == pair.django.result


@pytest.mark.parametrize(("name", "receivers"), CASE_PARAMS)
async def test_adelete_leaves_the_rows_django_s_delete_leaves(delete_env, name, receivers):
    # when
    pair = await compare(name, receivers=receivers)
    # then
    assert pair.ours.rows == pair.django.rows


@pytest.mark.parametrize("name", CHANGING)
async def test_adelete_cases_change_rows(delete_env, name):
    # when
    pair = await compare(name)
    # then: the comparison is not vacuous
    assert pair.changed is True


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_adelete_inside_async_atomic_matches_django(delete_env, name):
    # when: our side inside a block (its rows read through that block, then rolled back)
    pair = await compare(name, mode="in-block")
    # then
    assert (pair.ours.result, pair.ours.error, pair.ours.rows) == (
        pair.django.result,
        pair.django.error,
        pair.django.rows,
    )


# --------------------------------------------------------------------------- errors
@pytest.mark.parametrize("receivers", [False, True], ids=["no-receivers", "receivers"])
@pytest.mark.parametrize("name", ERRORS)
async def test_adelete_raises_django_s_error_with_its_message_and_objects(
    delete_env, name, receivers
):
    # when
    pair = await compare(name, receivers=receivers)
    # then
    assert pair.django.error is not None
    assert pair.ours.error == pair.django.error


@pytest.mark.parametrize("name", ERRORS)
async def test_a_refused_adelete_writes_nothing(delete_env, name):
    # when
    pair = await compare(name)
    # then
    assert pair.ours.rows == pair.seed


# --------------------------------------------------------------------------- signals and pks
@pytest.mark.parametrize("name", CASE_NAMES)
async def test_adelete_sends_django_s_signals_in_django_s_order(delete_env, name):
    # when
    pair = await compare(name, receivers=True)
    # then
    assert pair.ours.calls == pair.django.calls


async def test_adelete_sends_signals_for_a_cascade(delete_env):
    # when
    pair = await compare("hub-2", receivers=True)
    # then: the comparison above is not vacuous
    assert len(pair.ours.calls) > 2


@pytest.mark.parametrize("name", CHANGING)
async def test_adelete_sets_the_deleted_instances_pks_to_none(delete_env, name):
    # when
    pair = await compare(name, receivers=True)
    # then
    assert len(pair.django.pks_after) > 0  # not vacuous
    assert pair.ours.pks_after == pair.django.pks_after
    assert set(pair.ours.pks_after) <= {None, (None, None)}  # a composite key: one per field


# --------------------------------------------------------------------------- statement counts
@pytest.mark.parametrize(("name", "receivers"), COUNTED_PARAMS)
async def test_adelete_inside_a_block_runs_django_s_statements_in_django_s_order(
    delete_env, name, receivers
):
    # when: both sides inside a block (no BEGIN / COMMIT on either)
    pair = await compare(name, receivers=receivers, mode="in-block")
    # then: each statement's verb and table, not only their number
    assert pair.ours.shapes == pair.django.shapes
    assert pair.ours.statements == pair.django.statements


@pytest.mark.parametrize("name", ["hub-2", "hub-5-past-a-chunk", "artist-2-diamond", "rims"])
async def test_adelete_in_autocommit_runs_as_many_statements_as_django(delete_env, name):
    # when: both committed, BEGIN / COMMIT counted
    counts = await autocommit_counts(name)
    # then
    assert (counts.our_result, counts.our_error) == (counts.django_result, None)
    assert counts.ours == counts.django
    assert counts.our_controls == counts.django_controls
    assert counts.our_shapes == counts.django_shapes


@pytest.mark.parametrize("name", ["prefetch-related", "kiosks-only-pk"])
async def test_adelete_with_dropped_lookups_or_deferrals_runs_fewer_statements_than_django(
    delete_env, name
):
    # when: the prefetch lookups and the deferrals are dropped from the delete query (ADR-0013
    # Decision 1)
    pair = await compare(name, mode="in-block")
    # then
    assert pair.ours.statements < pair.django.statements


# --------------------------------------------------------------------------- pinned outcomes
async def test_adelete_of_a_db_hub_counts_only_the_hub(delete_env):
    # when: the database applies DB_CASCADE / DB_SET_NULL / DB_SET_DEFAULT
    pair = await compare("db-hub-0")
    # then
    assert pair.ours.result == ("int", 1, [("catalog.DbHub", 1)])


async def test_adelete_lets_the_database_delete_children_and_null_nullables(delete_env):
    # when
    pair = await compare("db-hub-0")
    # then: c-2 (db-hub-1) stays; n-0 loses its hub
    assert len(pair.ours.rows["catalog.DbChild"]) == 1
    assert pair.ours.rows["catalog.DbGrandchild"] == []
    assert pair.ours.rows["catalog.DbNullable"][0][1] is None


@PGCATALOG_ONLY
async def test_adelete_lets_the_database_set_the_default_on_postgresql(delete_env):
    # when
    pair = await compare("db-hub-0")
    # then: d-0 now references the fallback hub
    assert (
        pair.ours.rows["pgcatalog.DbDefaultChild"] == pair.django.rows["pgcatalog.DbDefaultChild"]
    )
    assert pair.ours.rows["pgcatalog.DbDefaultChild"][0][1] == DB_HUB_FALLBACK


async def test_adelete_of_a_hub_past_a_chunk_deletes_every_spoke(delete_env):
    # when: hub-5 has 120 spokes (GET_ITERATOR_CHUNK_SIZE is 100)
    pair = await compare("hub-5-past-a-chunk", receivers=True)
    # then: the hub, 120 spokes and 3 rims
    assert pair.ours.result == (
        "int",
        124,
        [("catalog.Hub", 1), ("catalog.Rim", 3), ("catalog.Spoke", 120)],
    )
    assert pair.ours.result == pair.django.result


async def test_adelete_resolves_the_restrict_diamond_through_the_artist(delete_env):
    # when: artist-2's album songs are its own; the cross song goes with the artist, and its note
    # (SongNote, CASCADE) with it
    pair = await compare("artist-2-diamond")
    # then
    assert pair.ours.result == (
        "int",
        6,
        [
            ("catalog.SongNote", 1),
            ("catalog.Song", 3),
            ("catalog.Album", 1),
            ("catalog.Artist", 1),
        ],
    )
    assert pair.django.result == pair.ours.result


# --------------------------------------------------------------------------- Hypothesis
# 25 examples: each runs two deletes and reads every compared table twice (about 0.5 s), so the
# CI profile's 200 would approach the 120 s test timeout; the cases above cover the handlers.
@settings(max_examples=25)
@given(spec=deletion_specs())
async def test_adelete_of_random_querysets_matches_django(delete_env, spec: DeletionSpec):
    # given: no receivers, receivers for every sender or for one model only
    build = build_spec(spec.root, spec.names)
    receivers = spec_receivers(spec.receivers)
    # when: our side inside a rolled-back block, so every example starts from the seed
    pair = await compare_build(build, receivers=receivers, mode="in-block")
    # then
    assert (
        pair.ours.result,
        pair.ours.error,
        pair.ours.rows,
        pair.ours.calls,
        pair.ours.shapes,
    ) == (
        pair.django.result,
        pair.django.error,
        pair.django.rows,
        pair.django.calls,
        pair.django.shapes,
    )


# --------------------------------------------------------------------------- review additions
async def test_adelete_sends_no_signal_for_an_auto_created_through_model(delete_env):
    # when: with receivers the tag's M2M through rows are collected, not fast-deleted
    pair = await compare("tag-0", receivers=True)
    # then: counted, never signalled (as in Django)
    assert "catalog.Book_tags" in result_labels(pair.ours)
    assert "catalog.Book_tags" not in signalled_senders(pair.ours)
    assert pair.ours.calls == pair.django.calls


async def test_adelete_collects_a_row_reached_twice_once(delete_env):
    # when: child-0-0 is selected and is also root-0's child
    pair = await compare("categories-collected-twice", receivers=True)
    # then: root-0, its 2 children and the 2 grandchildren, each once
    assert pair.ours.result == ("int", 5, [("catalog.Category", 5)])
    assert pair.ours.result == pair.django.result


async def test_adelete_gives_receivers_fully_loaded_instances_of_a_deferred_queryset(delete_env):
    # when: the user's QuerySet is only("pk") (Django would hand on the deferred instances)
    deferred = await deferred_fields_seen("only-pk")
    # then
    assert len(deferred) > 0
    assert set(deferred) == {()}


@pytest.mark.parametrize("name", sorted(POST_INIT_READERS))
async def test_adelete_with_a_post_init_receiver_reading_a_field_matches_django(delete_env, name):
    # when: a cascaded model's post_init receiver reads a field (Django defers it and loads it per
    # instance; we load every field instead of raising SynchronousOnlyOperation)
    pair = await compare_with_post_init_reader(name)
    # then
    assert pair.ours.error is None
    assert (pair.ours.result, pair.ours.rows) == (pair.django.result, pair.django.rows)


@pytest.mark.parametrize("name", sorted(POST_INIT_READERS))
async def test_a_post_init_reader_case_reaches_a_deferred_cascade_in_django(delete_env, name):
    # when: both sides inside a block
    pair = await compare_with_post_init_reader(name, mode="in-block")
    # then: Django loaded the deferred field with extra queries, so the case reaches `can_defer`
    assert pair.django.statements > pair.ours.statements


async def test_adelete_hands_receivers_the_queryset_aq_wrapped_as_origin(delete_env):
    # when
    origins = await origin_identity("hub-2")
    # then: not the delete query, as Django's receivers get the QuerySet delete() ran on
    assert origins.calls > 0
    assert (origins.all_the_wrapped_queryset, origins.django_all_the_queryset) == (True, True)


@pytest.mark.parametrize("kind", MANAGER_KINDS)
async def test_adelete_of_a_manager_s_all_matches_django(delete_env, kind):
    # when
    ours, django = await manager_all_deletes(kind)
    # then
    assert ours == django
    assert ours[1] > 0

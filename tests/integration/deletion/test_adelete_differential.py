"""`aq(qs).adelete()` gives Django's `qs.delete()` answer on the live database (ADR-0013
Validation): the result (total and per-model counts, in Django's order), the rows every on_delete
table keeps (CASCADE, nullable CASCADE, PROTECT, RESTRICT and its diamond, SET_NULL, SET_DEFAULT,
SET(value), DO_NOTHING, the DB_* handlers, an MTI parent), `ProtectedError` / `RestrictedError`
with Django's message and objects, the model signals with their arguments, the pks of the deleted
instances and the statement counts, in autocommit and inside `async_atomic`."""

import pytest
from hypothesis import given, settings

from harness.catalog.models import DB_HUB_FALLBACK
from tests.support.backends import POSTGRESQL_ONLY, XFAIL_UNTIL_ASYNCMY
from tests.support.deletion.live import (
    CASE_NAMES,
    CASE_PARAMS,
    CHANGING,
    CHANGING_WITH_RECEIVERS,
    COUNTED_PARAMS,
    ERRORS,
    RECEIVER_CASE_NAMES,
    autocommit_counts,
    build_spec,
    compare,
    compare_build,
)
from tests.support.strategies import DeletionSpec, deletion_specs

pytestmark = XFAIL_UNTIL_ASYNCMY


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
@pytest.mark.parametrize("name", RECEIVER_CASE_NAMES)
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


@pytest.mark.parametrize("name", CHANGING_WITH_RECEIVERS)
async def test_adelete_sets_the_deleted_instances_pks_to_none(delete_env, name):
    # when
    pair = await compare(name, receivers=True)
    # then
    assert pair.ours.pks_after == pair.django.pks_after
    assert set(pair.ours.pks_after) <= {None}


# --------------------------------------------------------------------------- statement counts
@pytest.mark.parametrize(("name", "receivers"), COUNTED_PARAMS)
async def test_adelete_inside_a_block_runs_as_many_statements_as_django(
    delete_env, name, receivers
):
    # when: both sides inside a block (no BEGIN / COMMIT on either)
    pair = await compare(name, receivers=receivers, mode="in-block")
    # then
    assert pair.ours.statements == pair.django.statements


@pytest.mark.parametrize("name", ["hub-2", "hub-5-past-a-chunk", "artist-2-diamond", "rims"])
async def test_adelete_in_autocommit_runs_as_many_statements_as_django(delete_env, name):
    # when: both committed, BEGIN / COMMIT counted
    counts = await autocommit_counts(name)
    # then
    assert counts.ours == counts.django
    assert counts.our_controls == counts.django_controls


async def test_adelete_with_prefetch_related_runs_fewer_statements_than_django(delete_env):
    # when: the prefetch lookups are dropped from the delete query (ADR-0013 Decision 1)
    pair = await compare("prefetch-related", mode="in-block")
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


@POSTGRESQL_ONLY
async def test_adelete_lets_the_database_set_the_default_on_postgresql(delete_env):
    # when
    pair = await compare("db-hub-0")
    # then: d-0 now references the fallback hub
    assert pair.ours.rows["catalog.DbDefaultChild"] == pair.django.rows["catalog.DbDefaultChild"]
    assert pair.ours.rows["catalog.DbDefaultChild"][0][1] == DB_HUB_FALLBACK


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
    # when: artist-2's album songs are its own; the cross song goes with the artist
    pair = await compare("artist-2-diamond")
    # then
    assert pair.ours.result == (
        "int",
        5,
        [("catalog.Song", 3), ("catalog.Album", 1), ("catalog.Artist", 1)],
    )


# --------------------------------------------------------------------------- Hypothesis
@settings(max_examples=25)
@given(spec=deletion_specs())
async def test_adelete_of_random_querysets_matches_django(delete_env, spec: DeletionSpec):
    # given
    build = build_spec(spec.root, spec.names)
    # when: our side inside a rolled-back block, so every example starts from the seed
    pair = await compare_build(build, mode="in-block")
    # then
    assert (pair.ours.result, pair.ours.error, pair.ours.rows) == (
        pair.django.result,
        pair.django.error,
        pair.django.rows,
    )

"""The write cores of `engine.write` (ADR-0013 Decision 8) driven by `run_core` give Django's answer
on the live database: the count `QuerySet._raw_delete`, `QuerySet.update`, `UpdateQuery.update_batch`
and `DeleteQuery.delete_batch` return (with its type) and the rows they leave, in autocommit and
inside `async_atomic`; a rolled-back block leaves the data as it was.

The cases cover the MySQL / MariaDB paths too: an UPDATE counts matched rows (`FOUND_ROWS`), a
join takes MySQL's pk pre-select (`update_can_self_select = False`), a self-referencing subquery
DELETE takes the derived-table path (`delete_can_self_reference_subquery = False`)."""

import pytest

from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.engine.live_writes import (
    DELETE_BATCHES,
    RAW_DELETES,
    UPDATE_BATCHES,
    UPDATES,
    compare,
    rolled_back,
)

pytestmark = XFAIL_UNTIL_ASYNCMY

RAW_DELETE_NAMES = sorted(RAW_DELETES)
UPDATE_NAMES = sorted(UPDATES)
UPDATE_BATCH_NAMES = sorted(UPDATE_BATCHES)
DELETE_BATCH_NAMES = sorted(DELETE_BATCHES)


# --------------------------------------------------------------------------- _raw_delete
@pytest.mark.parametrize("name", RAW_DELETE_NAMES)
async def test_raw_delete_core_returns_the_count_of_django_s_raw_delete(write_env, name):
    # when
    pair = await compare("raw-delete", name)
    # then
    assert pair.ours.result == pair.django.result


@pytest.mark.parametrize("name", RAW_DELETE_NAMES)
async def test_raw_delete_core_leaves_the_rows_django_s_raw_delete_leaves(write_env, name):
    # when
    pair = await compare("raw-delete", name)
    # then
    assert pair.ours.rows == pair.django.rows


@pytest.mark.parametrize("name", ["filtered", "through-a-join", "self-referencing-subquery"])
async def test_raw_delete_cases_delete_rows(write_env, name):
    # when
    pair = await compare("raw-delete", name)
    # then: the comparison is not vacuous
    assert pair.changed is True


@pytest.mark.parametrize("name", RAW_DELETE_NAMES)
async def test_raw_delete_core_inside_async_atomic_matches_django(write_env, name):
    # when
    pair = await compare("raw-delete", name, mode="atomic")
    # then
    assert (pair.ours.result, pair.ours.rows) == (pair.django.result, pair.django.rows)


async def test_raw_delete_core_of_nothing_returns_none_like_django(write_env):
    # when
    pair = await compare("raw-delete", "empty")
    # then
    assert pair.ours.result == pair.django.result == ("NoneType", None)


# --------------------------------------------------------------------------- update
@pytest.mark.parametrize("name", UPDATE_NAMES)
async def test_update_queryset_core_returns_the_count_of_django_s_update(write_env, name):
    # when
    pair = await compare("update", name)
    # then
    assert pair.ours.result == pair.django.result


@pytest.mark.parametrize("name", UPDATE_NAMES)
async def test_update_queryset_core_leaves_the_rows_django_s_update_leaves(write_env, name):
    # when
    pair = await compare("update", name)
    # then
    assert pair.ours.rows == pair.django.rows


@pytest.mark.parametrize("name", UPDATE_NAMES)
async def test_update_queryset_core_inside_async_atomic_matches_django(write_env, name):
    # when
    pair = await compare("update", name, mode="atomic")
    # then
    assert (pair.ours.result, pair.ours.rows) == (pair.django.result, pair.django.rows)


@pytest.mark.parametrize(
    "name",
    ["filtered", "expression", "through-a-join", "mti-ancestor-field", "mti-both-tables"],
)
async def test_update_cases_change_rows(write_env, name):
    # when
    pair = await compare("update", name)
    # then: the comparison is not vacuous
    assert pair.changed is True


@pytest.mark.parametrize("name", ["unchanged-values", "same-value-twice"])
async def test_an_update_that_changes_nothing_counts_the_matched_rows(write_env, name):
    # when
    pair = await compare("update", name)
    # then: never zero, on every backend (FOUND_ROWS on MySQL / MariaDB)
    assert pair.ours.result == pair.django.result
    assert pair.ours.result[1] > 0


async def test_an_mti_update_of_a_parent_field_counts_the_ancestor_rows(write_env):
    # when
    pair = await compare("update", "mti-ancestor-field")
    # then: the child's own UPDATE has no values; Django counts the ancestor UPDATE
    assert pair.ours.result == pair.django.result == ("int", 3)


@pytest.mark.parametrize("name", ["mti-empty", "mti-no-match", "no-match", "empty"])
async def test_an_update_of_nothing_counts_zero_like_django(write_env, name):
    # when
    pair = await compare("update", name)
    # then
    assert pair.ours.result == pair.django.result == ("int", 0)


async def test_a_composite_pk_update_through_a_join_changes_rows(write_env):
    # when: MySQL pre-selects the `(book, number)` tuples; PostgreSQL uses a subquery
    pair = await compare("update", "composite-pk-through-a-join")
    # then
    assert (pair.ours.result, pair.ours.rows) == (pair.django.result, pair.django.rows)
    assert pair.changed is True


# --------------------------------------------------------------------------- batches
@pytest.mark.parametrize("name", UPDATE_BATCH_NAMES)
async def test_update_batch_core_leaves_the_rows_django_s_update_batch_leaves(write_env, name):
    # when: the pks cross a GET_ITERATOR_CHUNK_SIZE boundary
    pair = await compare("update-batch", name)
    # then
    assert (pair.ours.result, pair.ours.rows) == (pair.django.result, pair.django.rows)
    assert pair.changed is True


@pytest.mark.parametrize("name", UPDATE_BATCH_NAMES)
async def test_update_batch_core_inside_async_atomic_matches_django(write_env, name):
    # when
    pair = await compare("update-batch", name, mode="atomic")
    # then
    assert (pair.ours.result, pair.ours.rows) == (pair.django.result, pair.django.rows)


@pytest.mark.parametrize("name", DELETE_BATCH_NAMES)
async def test_delete_batch_core_returns_the_count_of_django_s_delete_batch(write_env, name):
    # when: the pks cross a GET_ITERATOR_CHUNK_SIZE boundary (with pks no row has)
    pair = await compare("delete-batch", name)
    # then
    assert pair.ours.result == pair.django.result


@pytest.mark.parametrize("name", DELETE_BATCH_NAMES)
async def test_delete_batch_core_leaves_the_rows_django_s_delete_batch_leaves(write_env, name):
    # when
    pair = await compare("delete-batch", name)
    # then
    assert pair.ours.rows == pair.django.rows
    assert pair.changed is True


@pytest.mark.parametrize("name", DELETE_BATCH_NAMES)
async def test_delete_batch_core_inside_async_atomic_matches_django(write_env, name):
    # when
    pair = await compare("delete-batch", name, mode="atomic")
    # then
    assert (pair.ours.result, pair.ours.rows) == (pair.django.result, pair.django.rows)


# --------------------------------------------------------------------------- rollback
@pytest.mark.parametrize(
    ("kind", "name"),
    [
        ("raw-delete", "filtered"),
        ("update", "through-a-join"),
        ("update", "mti-ancestor-field"),
        ("update-batch", "one-table"),
        ("delete-batch", "comments"),
    ],
)
async def test_a_rolled_back_block_leaves_the_data_unchanged(write_env, kind, name):
    # when
    outcome = await rolled_back(kind, name)
    # then: the core returned Django's answer inside the block, the write was real (Django's side
    # changed rows), and nothing of it is left
    assert (outcome.error, outcome.result) == (None, outcome.django.result)
    assert outcome.wrote is True
    assert outcome.rows_after == outcome.rows_before

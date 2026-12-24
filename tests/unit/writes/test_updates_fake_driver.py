"""``aupdate()``, ``abulk_update()``, ``aget_or_create()`` and ``aupdate_or_create()`` on the recording driver
(no database; #21, ADR-0014 Decision 12): the statements and their transaction, cancellation, the fetch
mode. The values are compared with Django's in tests/integration/writes."""

import pytest

from asyncopation._django.create import update_or_create_fields
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from tests.support.writes.fake import (
    bulk_update_batch,
    cancelled,
    count,
    duplicate,
    fetch_modes_of_the_results,
    loaded_plain,
    lookup_of_an_update_or_create,
    marked_put,
    names,
    rows,
    rows_after_an_update,
    rows_after_an_update_of_a_prefetched_relation,
    run,
    two_loaded_without_name,
    updates,
)
from tests.support.writes.models import StampedChild, StampedKey

FOUND = [(1, "n")]
NOT_FOUND = []


# -- aupdate() ----------------------------------------------------------------------------------------
async def test_aupdate_is_one_statement_and_returns_its_row_count(compile_env):
    # when
    updated = await run(compile_env, updates("aupdate", name="x"), count(3))
    # then
    assert (updated.error, updated.result, updated.statements) == (None, 3, ["UPDATE"])


async def test_rows_read_after_aupdate_on_an_evaluated_queryset_are_new_and_raise(compile_env):
    # when
    before, after, mode = await rows_after_an_update(compile_env)
    # then: read again, and no longer in the caller's fetch mode
    assert (before, after, mode) == (["old"], ["new"], FETCH_RAISE_PEERS)


async def test_rows_read_after_aupdate_on_a_prefetched_manager_are_new(
    compile_env, related_managers
):
    # when
    rows_read = await rows_after_an_update_of_a_prefetched_relation(compile_env)
    # then: all() is a new query again, not the rows of the read before it
    assert rows_read == [["old"], ["new"], []]


# -- abulk_update() -------------------------------------------------------------------------------------
async def test_abulk_update_runs_its_batches_in_one_transaction(compile_env):
    # given
    call = updates("abulk_update", [loaded_plain(), loaded_plain()], ["name"], batch_size=1)
    # when
    updated = await run(compile_env, call, count(1), count(1))
    # then
    assert (updated.error, updated.result) == (None, 2)
    assert updated.statements == ["begin", "UPDATE", "UPDATE", "commit"]


@pytest.mark.parametrize(
    ("asked", "size"),
    [
        pytest.param(None, 2, id="no-size"),
        pytest.param(5, 2, id="more-than-allowed"),
        pytest.param(1, 1, id="fewer-than-allowed"),
    ],
)
def test_a_batch_of_abulk_update_is_never_larger_than_the_backend_allows(asked, size):
    # when
    batch_size, fields = bulk_update_batch(asked, allowed=2)
    # then: the key counts twice, in the WHERE and in each WHEN
    assert (batch_size, fields) == (size, ["id", "id", "name"])


async def test_abulk_update_of_nothing_sends_nothing(compile_env):
    # when
    updated = await run(compile_env, updates("abulk_update", [], ["name"]))
    # then
    assert (updated.error, updated.result, updated.statements) == (None, 0, [])


async def test_abulk_update_loads_a_deferred_field_of_every_object_in_one_query(compile_env):
    # given
    objs = two_loaded_without_name()
    # when
    updated = await run(
        compile_env, updates("abulk_update", objs, ["name"]), [(1, "a"), (2, "b")], count(2)
    )
    # then: before the transaction
    assert updated.error is None
    assert updated.statements == ["SELECT", "begin", "UPDATE", "commit"]
    assert names(objs) == ["a", "b"]


async def test_a_cancelled_abulk_update_never_commits(compile_env):
    # given
    call = updates("abulk_update", [loaded_plain(), loaded_plain()], ["name"], batch_size=1)
    # when
    was_cancelled, statements = await cancelled(compile_env, call, count(1))
    # then
    assert (was_cancelled, statements) == (True, ["begin", "UPDATE", "rollback"])


# -- aget_or_create() ------------------------------------------------------------------------------------
async def test_a_found_object_is_one_query_without_a_transaction(compile_env):
    # when
    got = await run(compile_env, updates("aget_or_create", name="n"), FOUND)
    # then
    assert (got.result[0].pk, got.result[1], got.statements) == (1, False, ["SELECT"])


async def test_an_object_that_is_not_found_is_created_in_a_transaction(compile_env):
    # when
    got = await run(compile_env, updates("aget_or_create", name="n"), NOT_FOUND, rows((7,)))
    # then
    assert (got.result[0].pk, got.result[1]) == (7, True)
    assert got.statements == ["SELECT", "begin", "INSERT", "commit"]


async def test_an_object_another_task_created_meanwhile_is_read_again(compile_env):
    # when
    got = await run(compile_env, updates("aget_or_create", name="n"), NOT_FOUND, duplicate(), FOUND)
    # then
    assert (got.error, got.result[0].pk, got.result[1]) == (None, 1, False)
    assert got.statements == ["SELECT", "begin", "INSERT", "rollback", "SELECT"]


async def test_a_cancelled_creation_of_aget_or_create_never_commits(compile_env):
    # when
    was_cancelled, statements = await cancelled(
        compile_env, updates("aget_or_create", name="n"), NOT_FOUND
    )
    # then
    assert (was_cancelled, statements) == (True, ["SELECT", "begin", "rollback"])


async def test_an_integrity_error_of_another_constraint_is_raised(compile_env):
    # when
    got = await run(
        compile_env, updates("aget_or_create", name="n"), NOT_FOUND, duplicate(), NOT_FOUND
    )
    # then
    assert got.error == "IntegrityError"
    assert got.statements == ["SELECT", "begin", "INSERT", "rollback", "SELECT"]


async def test_the_results_of_both_raise_on_access(compile_env):
    # when
    modes = await fetch_modes_of_the_results(compile_env)
    # then
    assert modes == [FETCH_RAISE_PEERS] * 3


# -- aupdate_or_create() ----------------------------------------------------------------------------------
async def test_a_found_object_is_locked_and_saved_in_one_transaction(compile_env):
    # when
    put = await run(
        compile_env, updates("aupdate_or_create", {"name": "m"}, name="n"), FOUND, count(1)
    )
    # then
    assert (put.result[0].name, put.result[1]) == ("m", False)
    assert put.statements == ["begin", "SELECT", "UPDATE", "commit"]


async def test_empty_create_defaults_are_not_replaced_by_the_defaults(compile_env):
    # given
    call = updates("aupdate_or_create", {"name": "m"}, create_defaults={}, name="n")
    # when
    put = await run(compile_env, call, NOT_FOUND, rows((7,)))
    # then
    assert (put.error, put.result[0].name, put.result[1]) == (None, "n", True)


async def test_the_lookup_of_aupdate_or_create_locks_the_row(compile_env):
    # when
    sql = await lookup_of_an_update_or_create(compile_env)
    # then
    assert sql.endswith(" FOR UPDATE")


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        # a relation under both its names, never the key
        pytest.param(StampedKey, {"name", "plain", "plain_id", "changed"}, id="own"),
        # as in Django, not those of its parent
        pytest.param(StampedChild, {"name", "seen"}, id="child"),
    ],
)
def test_a_found_object_is_saved_with_the_fields_its_pre_save_sets(model, expected):
    # when
    fields = update_or_create_fields(model, {"name": "m"})
    # then
    assert fields == expected


async def test_the_creation_of_aupdate_or_create_has_its_own_savepoint(compile_env):
    # when
    put = await run(
        compile_env, updates("aupdate_or_create", {"name": "m"}, name="n"), NOT_FOUND, rows((7,))
    )
    # then
    assert (put.result[0].pk, put.result[1]) == (7, True)
    assert put.statements == [
        "begin",
        "SELECT",
        "savepoint",
        "INSERT",
        "release_savepoint",
        "commit",
    ]


async def test_a_cancelled_aupdate_or_create_never_commits(compile_env):
    # given
    call = updates("aupdate_or_create", {"name": "m"}, name="n")
    # when
    was_cancelled, statements = await cancelled(compile_env, call, FOUND)
    # then
    assert (was_cancelled, statements) == (True, ["begin", "SELECT", "rollback"])


async def test_aupdate_or_create_calls_the_asave_of_a_marked_model(compile_env):
    # when
    given = await marked_put(compile_env)
    # then
    assert given == {"using": "default", "update_fields": {"name"}}

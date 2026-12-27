"""What Django's own `a*` methods do inside an `async_atomic` block (docs/guide/transactions.md, ADR-0016)."""

import pytest

from tests.support.backends import EXPLAIN_ONLY
from tests.support.transaction.live_django import (
    a_read_of_django_in_a_block,
    a_receiver_that_writes,
    a_save_of_django_after_ours,
    an_explain_of_django_in_a_block,
    rows_after_a_refused_delete,
    rows_changed_by_a_rolled_back_block,
    tags_after_a_rolled_back_block,
)


@pytest.mark.parametrize("write", ["asave(obj)", "aobjects.acreate()", "adelete(obj)"])
async def test_a_rolled_back_block_undoes_asyncopation_s_writes(django_beside, write):
    # when
    refused, difference = await rows_changed_by_a_rolled_back_block(write)
    # then
    assert (refused, difference) == (False, 0)


@pytest.mark.parametrize(
    "write",
    [
        "obj.asave()",
        "objects.acreate()",
        "objects.abulk_create()",
        "obj.adelete()",
        "qs.aupdate()",
        "sync_to_async(atomic)",
    ],
)
async def test_django_s_own_writes_are_refused_in_a_block(django_beside, write):
    # when
    refused, difference = await rows_changed_by_a_rolled_back_block(write)
    # then
    assert (refused, difference) == (True, 0)


@pytest.mark.parametrize("write", ["aadd()", "aset()", "aremove()", "aclear()"])
async def test_django_s_many_to_many_writes_are_refused_in_a_block(django_beside, write):
    # when
    refused, tags = await tags_after_a_rolled_back_block(write)
    # then
    assert (refused, tags) == (True, {"old"})


@pytest.mark.parametrize(
    ("write", "changed"),
    [
        ("obj.asave()", 1),
        ("objects.acreate()", 1),
        ("obj.adelete()", -1),
        ("sync_to_async(atomic)", 1),
    ],
)
async def test_an_allowed_write_of_django_survives_the_rollback(django_beside, write, changed):
    # when
    refused, difference = await rows_changed_by_a_rolled_back_block(write, allowed=True)
    # then
    assert (refused, difference) == (False, changed)


async def test_an_allowed_many_to_many_write_survives_the_rollback(django_beside):
    # when
    refused, tags = await tags_after_a_rolled_back_block("aadd()", allowed=True)
    # then
    assert (refused, tags) == (False, {"old", "new"})


async def test_an_allowed_save_of_django_waits_for_the_lock_of_the_block_it_is_in(django_beside):
    # when: awaited in the block, it would wait for ever
    done_in_the_block, saved_after_it = await a_save_of_django_after_ours()
    # then
    assert (done_in_the_block, saved_after_it) == (False, True)


async def test_a_row_lock_of_django_is_refused_in_a_block(django_beside):
    # when
    refused, _ = await a_read_of_django_in_a_block(lock=True)
    # then
    assert refused is True


async def test_a_read_of_django_warns_in_a_block(django_beside):
    # when
    refused, warned = await a_read_of_django_in_a_block(lock=False)
    # then
    assert (refused, len(warned)) == (False, 1)
    assert "catalog_publisher" in warned[0].lower()


@EXPLAIN_ONLY
async def test_an_explain_of_django_warns_in_a_block(django_beside):
    # when
    refused, warned = await an_explain_of_django_in_a_block()
    # then
    assert (refused, len(warned)) == (False, 1)


@pytest.mark.parametrize("sender", ["adelete(obj)", "aget_or_create()", "aupdate_or_create()"])
async def test_a_receiver_that_writes_is_refused_in_a_transaction_of_ours(django_beside, sender):
    # when
    outcome = await a_receiver_that_writes(sender)
    # then
    assert outcome == (True, 0)


async def test_a_refused_receiver_rolls_the_deletion_back(django_beside):
    # when
    rows = await rows_after_a_refused_delete()
    # then
    assert rows == 1


@pytest.mark.parametrize("allowed", ["receiver", "caller"])
async def test_a_receiver_that_is_allowed_writes(django_beside, allowed):
    # when
    outcome = await a_receiver_that_writes("adelete(obj)", allowed=allowed)
    # then
    assert outcome == (False, 1)


async def test_a_receiver_of_a_multi_table_save_runs_outside_its_transaction(django_beside):
    # when
    outcome = await a_receiver_that_writes("asave(multi-table)")
    # then
    assert outcome == (False, 1)

"""What Django's own `a*` methods do inside an `async_atomic` block, as docs/guide/transactions.md says."""

import pytest

from tests.support.transaction.live_django import (
    a_save_of_django_after_ours,
    rows_changed_by_a_rolled_back_block,
)


@pytest.mark.parametrize(
    ("write", "changed"),
    [
        ("asave(obj)", 0),
        ("aobjects.acreate()", 0),
        ("adelete(obj)", 0),
        ("obj.asave()", 1),
        ("objects.acreate()", 1),
        ("obj.adelete()", -1),
    ],
)
async def test_a_rolled_back_block_undoes_only_asyncopation_s_writes(django_beside, write, changed):
    # when
    difference = await rows_changed_by_a_rolled_back_block(write)
    # then
    assert difference == changed


async def test_a_save_of_django_waits_for_the_lock_of_the_block_it_is_in(django_beside):
    # when: awaited in the block, it would wait for ever
    done_in_the_block, name = await a_save_of_django_after_ours()
    # then
    assert (done_in_the_block, name) == (False, "django-s")

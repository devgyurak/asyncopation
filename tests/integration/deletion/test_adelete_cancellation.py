"""A cancellation during `adelete()`'s atomic path (ADR-0013 Validation): an async receiver blocks
at its first call and the task is cancelled there. The block rolls back (nothing is deleted, even
after a model's rows were), no `post_delete` is sent after the cancellation, the instances keep
their pks and the pool returns to its baseline."""

import pytest

from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.deletion.live import cancelled_in_a_receiver

pytestmark = XFAIL_UNTIL_ASYNCMY

POINTS = ["pre_delete", "post_delete"]


@pytest.mark.parametrize("point", POINTS)
async def test_a_cancelled_adelete_propagates_the_cancellation(delete_env, point):
    # when
    outcome = await cancelled_in_a_receiver("hub-2", point)
    # then
    assert outcome.reached is True
    assert (outcome.cancelled, outcome.error) == (True, None)


@pytest.mark.parametrize("point", POINTS)
async def test_a_cancelled_adelete_rolls_back(delete_env, point):
    # when: at post_delete the hub's row was already deleted inside the block
    outcome = await cancelled_in_a_receiver("hub-2", point)
    # then
    assert outcome.reached is True
    assert outcome.rows_unchanged is True


@pytest.mark.parametrize(("point", "expected"), [("pre_delete", 0), ("post_delete", 1)])
async def test_a_cancelled_adelete_sends_no_post_delete_after_the_cancellation(
    delete_env, point, expected
):
    # when: at post_delete, only the blocked call itself
    outcome = await cancelled_in_a_receiver("hub-2", point)
    # then
    assert outcome.reached is True
    assert outcome.post_delete_calls == expected


@pytest.mark.parametrize("point", POINTS)
async def test_a_cancelled_adelete_leaves_the_instances_pks(delete_env, point):
    # when
    outcome = await cancelled_in_a_receiver("hub-2", point)
    # then
    assert outcome.pks_after != []
    assert None not in outcome.pks_after


@pytest.mark.parametrize("point", POINTS)
async def test_a_cancelled_adelete_returns_the_pool_to_its_baseline(delete_env, point):
    # when
    outcome = await cancelled_in_a_receiver("hub-2", point)
    # then
    assert outcome.reached is True
    assert outcome.pool_after == outcome.pool_before

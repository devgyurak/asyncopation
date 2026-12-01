"""A cancellation during `adelete()`'s atomic path (ADR-0013 Validation): an async receiver blocks
at its first call and the task is cancelled there. The block rolls back (nothing is deleted, even
after a model's rows were), no `post_delete` is sent after the cancellation, the instances keep
their pks and the pool returns to its baseline. Without receivers, a statement held by an
interceptor is cancelled: the collect phase's first SELECT, or the hub's DELETE on the atomic
path after earlier writes of the same block."""

import pytest

from tests.support.backends import (
    DEFERRED_CONSTRAINT_CHECKS_ONLY,
    NO_DEFERRED_CONSTRAINT_CHECKS_ONLY,
)
from tests.support.deletion.live import (
    STATEMENT_POINTS,
    cancelled_in_a_receiver,
    cancelled_in_a_statement,
)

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


@pytest.mark.parametrize(
    ("point", "seen"),
    [
        pytest.param("pre_delete", 1, id="pre_delete"),  # blocked at the hub's own pre_delete
        pytest.param("post_delete", 7, id="post_delete"),  # the hub, 3 spokes, 3 rims
    ],
)
async def test_a_cancelled_adelete_leaves_the_instances_pks(delete_env, point, seen):
    # when
    outcome = await cancelled_in_a_receiver("hub-2", point)
    # then
    assert len(outcome.pks_after) == seen
    assert None not in outcome.pks_after


@pytest.mark.parametrize("point", POINTS)
async def test_a_cancelled_adelete_returns_the_pool_to_its_baseline(delete_env, point):
    # when
    outcome = await cancelled_in_a_receiver("hub-2", point)
    # then
    assert outcome.reached is True
    assert outcome.pool_after == outcome.pool_before


# --------------------------------------------------------------------------- held statements
@pytest.mark.parametrize("point", sorted(STATEMENT_POINTS))
async def test_adelete_cancelled_in_a_statement_propagates_the_cancellation(delete_env, point):
    # when
    outcome = await cancelled_in_a_statement("hub-2", point)
    # then
    assert outcome.reached is True
    assert (outcome.cancelled, outcome.error) == (True, None)


@pytest.mark.parametrize(
    ("point", "writes"),
    [
        pytest.param("collect-select", 0, id="collect-select"),
        # the rims' fast delete and three field updates
        pytest.param(
            "hub-delete", 4, id="hub-delete-postgresql", marks=DEFERRED_CONSTRAINT_CHECKS_ONLY
        ),
        # and the nullable CASCADE's NULL update of the spokes (no deferred constraint checks)
        pytest.param(
            "hub-delete", 5, id="hub-delete-mysql-family", marks=NO_DEFERRED_CONSTRAINT_CHECKS_ONLY
        ),
    ],
)
async def test_adelete_cancelled_in_a_statement_rolls_back_its_writes(delete_env, point, writes):
    # when
    outcome = await cancelled_in_a_statement("hub-2", point)
    # then
    assert outcome.writes_before == writes
    assert outcome.rows_unchanged is True


@pytest.mark.parametrize("point", sorted(STATEMENT_POINTS))
async def test_adelete_cancelled_in_a_statement_returns_the_pool_to_its_baseline(delete_env, point):
    # when
    outcome = await cancelled_in_a_statement("hub-2", point)
    # then
    assert outcome.reached is True
    assert outcome.pool_after == outcome.pool_before

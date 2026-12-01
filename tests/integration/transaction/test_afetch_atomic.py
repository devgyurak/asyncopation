"""`afetch()` inside `async_atomic` (ADR-0010 Validation): its statements run on the block's
pinned connection (a relation, and a deferred field on both paths), and one from a `gather` child
raises `ConcurrentQueryError` (ADR-0001)."""

import pytest

from asyncopation import AFETCH_ONE, AFETCH_PEERS, ConcurrentQueryError
from tests.support.afetch_atomic import (
    afetch_in_a_gather_child_of_the_block,
    afetch_of_a_field_sees_the_block_s_own_update,
    afetch_sees_the_block_s_own_write,
)
from tests.support.transaction.live_sql import ScenarioError


async def test_afetch_inside_a_block_runs_on_the_pinned_connection(own_write_env):
    # when
    outcome = await afetch_sees_the_block_s_own_write()
    # then: it saw the block's uncommitted row, which the failed block rolled back
    assert outcome.bio_seen_inside == "written inside the block"
    assert isinstance(outcome.block_error, ScenarioError)
    assert outcome.profiles_after == 0


@pytest.mark.parametrize("mode", [AFETCH_PEERS, AFETCH_ONE])
async def test_afetch_of_a_field_inside_a_block_runs_on_the_pinned_connection(own_write_env, mode):
    # when
    outcome = await afetch_of_a_field_sees_the_block_s_own_update(mode)
    # then: it saw the block's uncommitted update, which the failed block rolled back
    assert outcome.title_seen_inside == "updated inside the block"
    assert isinstance(outcome.block_error, ScenarioError)
    assert outcome.title_after == "unchanged"


@pytest.mark.parametrize(
    ("name", "deferred"), [("author", False), ("author", True), ("title", True)]
)
async def test_afetch_from_a_gather_child_of_a_block_raises_concurrent_query_error(
    async_env, name, deferred
):
    # when: the relation's query, its deferred key's, or the field's is the first statement
    error = await afetch_in_a_gather_child_of_the_block(name, deferred=deferred)
    # then
    assert isinstance(error, ConcurrentQueryError)

"""Work inside an `async_atomic` block stays in its task (ADR-0011 Consequences, ADR-0001
Decisions 3 and 5), and the block's own reads see its uncommitted writes."""

import pytest

from asyncopation import ConcurrentQueryError
from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.transaction.live_sql import ScenarioError
from tests.support.transaction.live_tasks import (
    CHILD_WORK,
    aobjects_read_sees_own_write,
    child_on_commit_after_exit,
    gather_child_inside_block,
)

pytestmark = XFAIL_UNTIL_ASYNCMY


@pytest.mark.parametrize("kind", CHILD_WORK)
async def test_a_gather_child_inside_a_block_raises_concurrent_query_error(table, kind):
    # when
    outcome = await gather_child_inside_block(kind, table)
    # then
    assert isinstance(outcome.child_error, ConcurrentQueryError)


@pytest.mark.parametrize("kind", CHILD_WORK)
async def test_the_owner_still_commits_after_a_refused_child(table, kind):
    # when
    outcome = await gather_child_inside_block(kind, table)
    # then
    assert outcome.block_error is None
    assert outcome.rows == ["owner"]


async def test_a_child_calling_on_commit_after_the_block_exited_raises(table):
    # when
    error = await child_on_commit_after_exit()
    # then
    assert isinstance(error, ConcurrentQueryError)


async def test_an_aobjects_read_inside_a_block_sees_the_blocks_uncommitted_write(own_write_env):
    # when
    outcome = await aobjects_read_sees_own_write()
    # then
    assert outcome.seen_inside == 1


async def test_another_session_does_not_see_the_blocks_uncommitted_write(own_write_env):
    # when
    outcome = await aobjects_read_sees_own_write()
    # then
    assert outcome.seen_outside_during == 0


async def test_the_write_of_a_failed_block_is_rolled_back(own_write_env):
    # when
    outcome = await aobjects_read_sees_own_write()
    # then
    assert isinstance(outcome.block_error, ScenarioError)
    assert outcome.committed_after == 0

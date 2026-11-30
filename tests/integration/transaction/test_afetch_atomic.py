"""`afetch()` inside `async_atomic` (ADR-0010 Validation): its statements run on the block's
pinned connection, and one from a `gather` child raises `ConcurrentQueryError` (ADR-0001). Needs
the asyncmy driver on MySQL / MariaDB (#70)."""

from asyncopation import ConcurrentQueryError
from tests.support.afetch_atomic import (
    afetch_in_a_gather_child_of_the_block,
    afetch_sees_the_block_s_own_write,
)
from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.transaction.live_sql import ScenarioError

pytestmark = XFAIL_UNTIL_ASYNCMY


async def test_afetch_inside_a_block_runs_on_the_pinned_connection(own_write_env):
    # when
    outcome = await afetch_sees_the_block_s_own_write()
    # then: it saw the block's uncommitted row, which the failed block rolled back
    assert outcome.bio_seen_inside == "written inside the block"
    assert isinstance(outcome.block_error, ScenarioError)
    assert outcome.profiles_after == 0


async def test_afetch_from_a_gather_child_of_a_block_raises_concurrent_query_error(async_env):
    # when
    error = await afetch_in_a_gather_child_of_the_block()
    # then
    assert isinstance(error, ConcurrentQueryError)

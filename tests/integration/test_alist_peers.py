"""`alist()` instances are peers under `FETCH_RAISE_PEERS` (ADR-0010 Decision 1, Validation).

The peers lists are Django's own (`ModelIterable`, one `RelatedPopulator` per `select_related`
level), so their shape matches the sync ORM's `FETCH_PEERS`; reading an unloaded relation or field
still raises `FieldFetchBlocked` without any statement.
"""

import pytest

from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.peers import (
    PEERS_CASES,
    UNLOADED_ACCESSES,
    BlockedAccess,
    access_after_alist,
    alist_peers,
    shared_levels,
    sync_fetch_peers,
)

pytestmark = XFAIL_UNTIL_ASYNCMY


@pytest.mark.parametrize(("build", "paths"), PEERS_CASES)
async def test_each_level_of_alist_results_shares_one_peers_list(async_env, build, paths):
    # when
    levels = await alist_peers(build, paths)
    # then: one list per level, holding exactly that level's objects in row order
    assert levels == shared_levels(levels)


@pytest.mark.parametrize(("build", "paths"), PEERS_CASES)
async def test_the_peers_of_alist_results_match_the_sync_fetch_peers_ones(async_env, build, paths):
    # given
    django = await sync_fetch_peers(build, paths)
    # when
    ours = await alist_peers(build, paths)
    # then
    assert ours == django


@pytest.mark.parametrize(("build", "name"), UNLOADED_ACCESSES)
async def test_an_unloaded_access_after_alist_raises_without_a_statement(async_env, build, name):
    # when
    access = await access_after_alist(build, name)
    # then
    assert access == BlockedAccess(
        error="FieldFetchBlocked", notes=1, statements=0, sync_connections=0
    )

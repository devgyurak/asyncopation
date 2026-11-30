"""`afetch()` over instances of a `from_db()` override that does not accept `fetch_mode` (deprecated
in Django 6.1), the item ADR-0006 Decision 4's #85 amendment moved to the `afetch()` PR: the
materializer keeps such instances in the raising mode with one peers list per evaluation, so
`afetch()` batches them like any peers, and what it loads through such an override is
`FETCH_RAISE_PEERS` with one peers list too (ADR-0010 Decision 3). Needs the asyncmy driver on
MySQL / MariaDB (#70)."""

import pytest

from tests.support.afetch_differential import afetch_over_legacy_peers
from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.legacy_models import BookOfLegacyAuthor, LegacyFromDbAuthor

pytestmark = XFAIL_UNTIL_ASYNCMY

BUILDS = [
    pytest.param(
        lambda: LegacyFromDbAuthor.objects.order_by("pk")[:6], "publisher", id="legacy-peers"
    ),
    pytest.param(
        lambda: BookOfLegacyAuthor.objects.order_by("pk")[:6], "author", id="legacy-loaded"
    ),
]


@pytest.mark.parametrize(("build", "name"), BUILDS)
async def test_afetch_loads_the_relation_of_every_legacy_peer_in_one_statement(
    async_env, build, name
):
    # when
    load = await afetch_over_legacy_peers(build, name)
    # then
    assert (load.statements, load.keys_match) == (1, True)


@pytest.mark.parametrize(("build", "name"), BUILDS)
async def test_the_objects_afetch_loads_over_legacy_peers_raise_and_share_one_peers_list(
    async_env, build, name
):
    # when
    load = await afetch_over_legacy_peers(build, name)
    # then
    assert load.modes == {"FetchRaisePeers"}
    assert load.one_peers_list is True
    assert load.peers_lengths == {load.distinct}

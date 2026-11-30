"""Another alias nests independently of `default` (ADR-0011 Decision 4: one transaction state per
pinned executor), `on_commit(using=...)` included: a block on `other` inside a `default` block is
the outermost block of its own transaction."""

from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.transaction.live_aliases import other_alias_inside_a_failing_default_block
from tests.support.transaction.live_sql import ScenarioError

pytestmark = XFAIL_UNTIL_ASYNCMY


async def test_a_block_on_another_alias_commits_at_its_own_exit_inside_a_default_block(
    two_aliases,
):
    # when
    outcome = await other_alias_inside_a_failing_default_block(two_aliases)
    # then: committed and its hook ran before the default block ended
    assert outcome.committed_before_default_ended == ["b"]
    assert outcome.ran_before_default_ended == ["other-hook"]


async def test_a_rolled_back_default_block_leaves_the_other_alias_committed(two_aliases):
    # when
    outcome = await other_alias_inside_a_failing_default_block(two_aliases)
    # then
    assert isinstance(outcome.error, ScenarioError)
    assert outcome.rows == ["b"]
    assert outcome.ran == ["other-hook"]


async def test_another_alias_inside_a_default_block_opens_its_own_transaction(two_aliases):
    # when
    outcome = await other_alias_inside_a_failing_default_block(two_aliases)
    # then: BEGIN on `other`, not a savepoint of `default`'s transaction
    assert outcome.other_controls == ["BEGIN", "COMMIT"]
    assert outcome.default_controls == ["BEGIN", "ROLLBACK"]


async def test_both_aliases_return_their_pins(two_aliases):
    # when
    outcome = await other_alias_inside_a_failing_default_block(two_aliases)
    # then
    assert isinstance(outcome.error, ScenarioError)  # the scenario ran to the default block's exit
    assert outcome.in_flight == {"default": 0, "other": 0}

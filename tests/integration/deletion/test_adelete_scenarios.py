"""`aq(qs).adelete()` beyond the differential (ADR-0013 Decisions 1, 2 and 9): the refusals of
#22's last PR raise before any write; a delete inside an `async_atomic` block that rolls back
leaves the rows as they were; `Model.aobjects.filter(...).adelete()` is the same call; the
QuerySet's result cache is reset."""

import pytest

from tests.support.deletion.live import (
    REFUSED,
    deleted_on_another_alias,
    deleted_then_rolled_back,
    protected_error_caught_in_a_block,
    refused,
    rows_after_reuse,
    through_aobjects,
    with_a_querying_default,
    write_failure_caught_in_a_block,
)
from tests.support.deletion.scripted import missing_words


@pytest.mark.parametrize("name", sorted(REFUSED))
async def test_adelete_refuses_a_model_of_the_last_pr_with_not_implemented(delete_env, name):
    # when
    outcome = await refused(name)
    # then
    assert type(outcome.error) is NotImplementedError
    assert missing_words(outcome.error, ("#22",)) == []


@pytest.mark.parametrize("name", sorted(REFUSED))
async def test_a_refused_adelete_sends_no_write_and_changes_no_row(delete_env, name):
    # when
    outcome = await refused(name)
    # then
    assert outcome.writes == []
    assert outcome.rows_unchanged is True


async def test_adelete_refuses_an_mti_child_it_collects_because_of_receivers(delete_env):
    # when: with receivers the kiosk of venue kiosk-0 is collected instead of fast-deleted
    outcome = await refused("venue-of-a-kiosk", receivers=True)
    # then
    assert type(outcome.error) is NotImplementedError
    assert (outcome.writes, outcome.rows_unchanged) == ([], True)


@pytest.mark.parametrize("name", ["hub-2", "artist-2-diamond", "db-hub-0", "rims"])
async def test_adelete_inside_a_rolled_back_block_leaves_the_rows(delete_env, name):
    # when
    outcome = await deleted_then_rolled_back(name)
    # then
    assert outcome.rows_inside_changed is True
    assert outcome.rows_after_unchanged is True


@pytest.mark.parametrize("name", ["hub-4", "songs"])
async def test_aobjects_filter_adelete_matches_django(delete_env, name):
    # when
    ours, django = await through_aobjects(name)
    # then
    assert ours == django


async def test_adelete_resets_the_result_cache_so_the_queryset_reads_again(delete_env):
    # when
    count_before, rows_after = await rows_after_reuse("hub-4")
    # then
    assert count_before == 1
    assert rows_after == []


# --------------------------------------------------------------------------- README promises
async def test_a_protected_error_caught_inside_async_atomic_leaves_the_block_committable(
    delete_env,
):
    # when: the error comes from the collect phase, before any write
    outcome = await protected_error_caught_in_a_block()
    # then: the later delete in the same block is committed
    assert (outcome.caught, outcome.exit_error) == ("ProtectedError", None)
    assert outcome.later_committed is True


async def test_a_failure_after_a_write_caught_inside_async_atomic_fails_the_block_exit(delete_env):
    # when: a post_delete receiver raises after the hub's DELETE ran in the delete's block
    outcome = await write_failure_caught_in_a_block()
    # then: the outer block was marked; its exit raises and rolls back (ADR-0011 Decision 7)
    assert (outcome.caught, outcome.exit_error) == ("ReceiverError", "TransactionManagementError")
    assert outcome.rows_unchanged is True


async def test_a_set_default_default_that_queries_the_database_raises_synchronous_only(
    delete_env,
):
    # when: Fallback.defaulted's default reads a hub through the sync ORM
    outcome = await with_a_querying_default("hub-2")
    # then: raised in the collect phase, nothing written
    assert type(outcome.error).__name__ == "SynchronousOnlyOperation"
    assert (outcome.writes, outcome.rows_unchanged) == ([], True)


async def test_adelete_on_another_alias_runs_and_signals_there(two_alias_delete_env):
    # when: the QuerySet routes to `other` (`.using()`), a copy of `default`
    outcome = await deleted_on_another_alias()
    # then: the result is Django's, every receiver got `using="other"` and every statement ran there
    assert outcome.result == outcome.django_result
    assert outcome.usings == {"other"}
    assert outcome.statement_aliases == {"other"}

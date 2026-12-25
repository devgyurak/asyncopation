"""begin / commit / rollback and savepoints on a pooled connection."""

import pytest

from asyncopation.drivers.base import PoolStats
from tests.support.mysql_contract_streams import in_transaction_after, raw_begin_insert_exit
from tests.support.mysql_env import (
    MYSQL_FAMILY,
    insert_named,
    scratch_count,
    scratch_names,
    scratch_rows,
    settled_stats,
)
from tests.support.mysql_scenarios import rows_of
from tests.support.mysql_txn import (
    RELEASE_CASES,
    AfterCancelledReset,
    release_inside_a_transaction,
    release_with_a_cancelled_reset,
)

pytestmark = MYSQL_FAMILY


async def test_committed_rows_become_visible(single_driver, scratch):
    # given
    async with single_driver.connection() as conn:
        await conn.begin()
        await insert_named(conn, scratch, "a")
        # when
        await conn.commit()
    # then
    assert await scratch_names(scratch) == ["a"]


async def test_uncommitted_rows_are_invisible_to_other_connections(single_driver, scratch):
    # given
    async with single_driver.connection() as conn:
        await conn.begin()
        # when
        await insert_named(conn, scratch, "a")
        visible = await scratch_count(scratch)
        await conn.rollback()
    # then
    assert visible == 0


async def test_rolled_back_rows_disappear(single_driver, scratch):
    # given
    async with single_driver.connection() as conn:
        await conn.begin()
        await insert_named(conn, scratch, "a")
        # when
        await conn.rollback()
    # then
    assert await scratch_count(scratch) == 0


async def test_commit_returns_the_connection_to_autocommit(single_driver, scratch):
    # given
    async with single_driver.connection() as conn:
        await conn.begin()
        await conn.commit()
        # when
        await insert_named(conn, scratch, "a")
    # then
    assert await scratch_names(scratch) == ["a"]


async def test_rollback_returns_the_connection_to_autocommit(single_driver, scratch):
    # given
    async with single_driver.connection() as conn:
        await conn.begin()
        await conn.rollback()
        # when
        await insert_named(conn, scratch, "a")
    # then
    assert await scratch_names(scratch) == ["a"]


async def test_a_connection_released_inside_a_transaction_is_rolled_back(single_driver, scratch):
    # given
    async with single_driver.connection() as conn:
        await conn.begin()
        await insert_named(conn, scratch, "a")
    # when
    autocommit = (await rows_of(single_driver, "SELECT @@autocommit"))[0][0]
    # then
    assert await scratch_count(scratch) == 0
    assert autocommit == 1


@pytest.mark.parametrize("case", RELEASE_CASES)
async def test_a_write_left_in_a_released_transaction_is_rolled_back(scratch, case):
    # when
    released = await release_inside_a_transaction(scratch, case)
    # then
    assert released.survivors == 0
    assert released.seen_by_next_borrower == 0
    assert released.next_autocommit == 1


@pytest.mark.parametrize("case", RELEASE_CASES)
async def test_a_connection_released_inside_a_transaction_is_rolled_back_and_kept(scratch, case):
    # when
    released = await release_inside_a_transaction(scratch, case)
    # then
    assert released.same_connection is True


async def test_the_after_error_case_really_hits_a_server_error(scratch):
    # when
    released = await release_inside_a_transaction(scratch, "after-error")
    # then: unknown column (1054), Django's class for it as with mysqlclient (not asyncmy's own)
    assert released.error == "django.db.utils.OperationalError"


async def test_a_connection_released_inside_a_transaction_returns_to_the_pool(single_driver):
    # given
    async with single_driver.connection() as conn:
        await conn.begin()
    # when
    stats = await settled_stats(single_driver, min_idle=1)
    # then
    assert stats == PoolStats(in_use=0, idle=1, waiting=0)


async def test_rollback_to_savepoint_undoes_only_later_changes(single_driver, scratch):
    # given
    async with single_driver.connection() as conn:
        await conn.begin()
        await insert_named(conn, scratch, "a")
        await conn.savepoint("sp1")
        await insert_named(conn, scratch, "b")
        # when
        await conn.rollback_to_savepoint("sp1")
        await conn.commit()
    # then
    assert await scratch_names(scratch) == ["a"]


async def test_release_savepoint_keeps_the_changes(single_driver, scratch):
    # given
    async with single_driver.connection() as conn:
        await conn.begin()
        await conn.savepoint("sp1")
        await insert_named(conn, scratch, "a")
        # when
        await conn.release_savepoint("sp1")
        await conn.commit()
    # then
    assert await scratch_names(scratch) == ["a"]


@pytest.mark.parametrize("name", ["select", "my savepoint", "sp-1", "spé", "sp;1"])
async def test_savepoint_names_are_quoted(single_driver, scratch, name):
    # given
    async with single_driver.connection() as conn:
        await conn.begin()
        await conn.savepoint(name)
        await insert_named(conn, scratch, "a")
        # when
        await conn.rollback_to_savepoint(name)
        await conn.release_savepoint(name)
        await conn.commit()
    # then
    assert await scratch_count(scratch) == 0


async def test_nested_savepoints_roll_back_to_the_named_one(single_driver, scratch):
    # given
    async with single_driver.connection() as conn:
        await conn.begin()
        await conn.savepoint("outer")
        await insert_named(conn, scratch, "a")
        await conn.savepoint("inner")
        await insert_named(conn, scratch, "b")
        # when
        await conn.rollback_to_savepoint("outer")
        await conn.commit()
    # then
    assert await scratch_count(scratch) == 0


async def test_a_connection_whose_reset_rollback_is_cancelled_is_discarded_and_the_next_is_clean(
    single_driver, scratch
):
    # when
    outcome = await release_with_a_cancelled_reset(single_driver, scratch)
    # then: never reused, and the next borrower neither sees nor commits the write
    assert outcome == AfterCancelledReset(
        reached=True,
        propagated=True,
        same_connection=False,
        seen_by_next_borrower=0,
        next_autocommit=1,
        committed=0,
    )


async def test_a_cancellation_landing_only_on_the_reset_rollback_propagates(single_driver, scratch):
    # when: the body ends normally inside its transaction; only the reset's ROLLBACK is cancelled
    outcome = await release_with_a_cancelled_reset(single_driver, scratch, cancelled_in="reset")
    # then: the cancellation is not swallowed, and the connection is discarded as above
    assert outcome == AfterCancelledReset(
        reached=True,
        propagated=True,
        same_connection=False,
        seen_by_next_borrower=0,
        next_autocommit=1,
        committed=0,
    )


async def test_a_transaction_reads_its_own_uncommitted_rows(single_driver, scratch):
    # given
    async with single_driver.connection() as conn:
        await conn.begin()
        await insert_named(conn, scratch, "a")
        # when
        rows = await scratch_rows(conn, scratch)
        await conn.rollback()
    # then
    assert rows == [("a", 0)]


async def test_raw_begin_released_normally_does_not_leak_rows_to_the_next_borrower(
    single_driver, scratch
):
    # when
    released = await raw_begin_insert_exit(single_driver, scratch)
    # then
    assert released.next_names == []
    assert released.committed == 0


async def test_raw_begin_released_normally_hands_back_a_connection_outside_a_transaction(
    single_driver, scratch
):
    # when
    released = await raw_begin_insert_exit(single_driver, scratch)
    # then
    assert released.next_autocommit == 1
    assert released.next_in_transaction is False


async def test_raw_begin_released_normally_is_rolled_back_on_a_connection_the_pool_keeps(
    single_driver, scratch
):
    # when
    released = await raw_begin_insert_exit(single_driver, scratch)
    # then: the release rolled the transaction back; the pool did not have to drop the connection
    assert released.same_connection is True


async def test_a_connection_is_in_a_transaction_after_begin(single_driver):
    # when
    inside = await in_transaction_after(single_driver, None)
    # then
    assert inside is True


@pytest.mark.parametrize("ending", ["commit", "rollback"])
async def test_a_connection_is_outside_a_transaction_after_it_ends(single_driver, ending):
    # when
    inside = await in_transaction_after(single_driver, ending)
    # then
    assert inside is False

"""The driver's return contract (ADR-0003 Decision 7 amendment, #19 / PR #78): a connection
returned to the pool while a transaction is open or failed is rolled back - or discarded when that
rollback is cancelled - before any later borrower gets it; the next borrower starts in autocommit
with no open stream and does not see the uncommitted write. `async_atomic` relies on it
(ADR-0011 Decision 9).

PostgreSQL only for now. The asyncmy case is added by whichever of the asyncmy driver PR (#7 /
#70) and the `async_atomic` PR (#19) lands later, as ADR-0003's Validation item says."""

import pytest

from tests.support.backends import CLIENT_BOUND_TO_BACKEND, NEEDS_SERVER_SIDE_CURSORS
from tests.support.drivers import POSTGRES_ONLY
from tests.support.transaction.live_return import (
    return_inside_transaction,
    return_with_cancelled_reset,
)

pytestmark = POSTGRES_ONLY

LEFT_WITH = pytest.mark.parametrize("how", ["open", "failed", "stream"])


@LEFT_WITH
async def test_a_connection_returned_inside_a_transaction_is_rolled_back(
    single_driver, scratch, how
):
    # when
    outcome = await return_inside_transaction(single_driver, scratch, how)
    # then
    assert outcome.committed == 0


@LEFT_WITH
async def test_the_next_borrower_does_not_see_the_uncommitted_write(single_driver, scratch, how):
    # when
    outcome = await return_inside_transaction(single_driver, scratch, how)
    # then
    assert outcome.rows_seen == []


@LEFT_WITH
async def test_the_next_borrower_starts_in_autocommit(single_driver, scratch, how):
    # when
    outcome = await return_inside_transaction(single_driver, scratch, how)
    # then
    assert outcome.in_transaction is False


@NEEDS_SERVER_SIDE_CURSORS
@LEFT_WITH
async def test_the_next_borrower_has_no_open_stream(single_driver, scratch, how):
    # when
    outcome = await return_inside_transaction(single_driver, scratch, how)
    # then
    assert outcome.open_cursors == 0


@CLIENT_BOUND_TO_BACKEND
@LEFT_WITH
async def test_a_rolled_back_connection_is_reused(single_driver, scratch, how):
    # when
    outcome = await return_inside_transaction(single_driver, scratch, how)
    # then
    assert outcome.same_backend is True


async def test_a_connection_whose_reset_rollback_is_cancelled_is_discarded(single_driver, scratch):
    # when
    outcome = await return_with_cancelled_reset(single_driver, scratch)
    # then
    assert outcome.same_backend is False


async def test_after_a_cancelled_reset_the_next_borrower_is_clean(single_driver, scratch):
    # when
    outcome = await return_with_cancelled_reset(single_driver, scratch)
    # then
    assert (outcome.rows_seen, outcome.in_transaction, outcome.open_cursors) == ([], False, 0)
    assert outcome.committed == 0

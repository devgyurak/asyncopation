"""`update_queryset_core` of an MTI update whose ancestor is OFF the primary-key chain gives
Django's answer on the live database (review M6 of #22): the count `QuerySet.update` returns (with
its type) and the rows it leaves in the child and both ancestor tables. `Kid(Base, Extra)`: the
`Extra` rows of the kids have other ids than the kids' own pks, so an ancestor UPDATE filtered by
the wrong column changes other rows."""

import pytest

from tests.support.engine.mti_writes import LIVE_UPDATES, compare_mti_update

NAMES = sorted(LIVE_UPDATES)


@pytest.mark.parametrize("name", NAMES)
async def test_an_off_chain_mti_update_returns_the_count_of_django_s_update(mti_tables, name):
    # when
    pair = await compare_mti_update(name)
    # then
    assert pair.ours.result == pair.django.result


@pytest.mark.parametrize("name", NAMES)
async def test_an_off_chain_mti_update_leaves_the_rows_django_s_update_leaves(mti_tables, name):
    # when
    pair = await compare_mti_update(name)
    # then
    assert pair.ours.rows == pair.django.rows


@pytest.mark.parametrize("name", ["off-chain-ancestor", "both-ancestors", "all-three-tables"])
async def test_the_off_chain_mti_update_cases_change_rows(mti_tables, name):
    # when
    pair = await compare_mti_update(name)
    # then: the comparison is not vacuous
    assert pair.changed is True

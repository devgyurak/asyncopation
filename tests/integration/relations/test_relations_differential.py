"""`aadd()`, `aremove()`, `aclear()`, `aset()` and the many-to-many `acreate()` family beside Django's sync
related managers (ADR-0021)."""

import pytest

from tests.support.relations.live import AUTOCOMMIT, CASE_NAMES, compare, without_pks

RECEIVERS = [pytest.param(False, id="no-receivers"), pytest.param(True, id="receivers")]


@pytest.mark.parametrize("name", AUTOCOMMIT)
async def test_a_relation_write_matches_django(write_env, name):
    # when
    pair = await compare(name)
    # then
    assert pair.ours.error == pair.django.error
    assert pair.ours.result == pair.django.result
    assert pair.ours.instances == pair.django.instances
    assert pair.ours.rows == pair.django.rows


@pytest.mark.parametrize("name", AUTOCOMMIT)
async def test_a_relation_write_sends_django_s_signals(write_env, name):
    # when
    pair = await compare(name, receivers=True)
    # then
    assert pair.ours.error == pair.django.error
    assert pair.ours.calls == pair.django.calls
    assert pair.ours.rows == pair.django.rows


@pytest.mark.parametrize("receivers", RECEIVERS)
@pytest.mark.parametrize("name", CASE_NAMES)
async def test_a_relation_write_in_a_block_runs_django_s_statements(write_env, name, receivers):
    # when
    pair = await compare(name, receivers=receivers, mode="in-block")
    # then
    assert pair.ours.error == pair.django.error
    assert pair.ours.shapes == pair.django.shapes
    assert pair.ours.rows == pair.django.rows


@pytest.mark.parametrize("receivers", RECEIVERS)
@pytest.mark.parametrize("name", CASE_NAMES)
async def test_a_committed_relation_write_opens_django_s_transactions(write_env, name, receivers):
    # when: both sides commit
    pair = await compare(name, receivers=receivers, mode="committed")
    # then: BEGIN / COMMIT / ROLLBACK included
    assert without_pks(pair.ours.error) == without_pks(pair.django.error)
    assert pair.ours.shapes == pair.django.shapes

"""`asave()`, `acreate()` and `abulk_create()` beside Django's sync methods (ADR-0014)."""

import pytest

from tests.support.writes.live import (
    CASE_NAMES,
    CHANGING,
    compare,
)


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_a_write_matches_django(write_env, name):
    # when
    pair = await compare(name)
    # then
    assert pair.ours.error == pair.django.error
    assert pair.ours.result == pair.django.result
    assert pair.ours.instances == pair.django.instances
    assert pair.ours.rows == pair.django.rows


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_a_write_sends_django_s_signals(write_env, name):
    # when
    pair = await compare(name, receivers=True)
    # then
    assert pair.ours.calls == pair.django.calls
    assert pair.ours.rows == pair.django.rows


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_a_write_in_a_block_runs_django_s_statements(write_env, name):
    # when
    pair = await compare(name, mode="in-block")
    # then
    assert pair.ours.error == pair.django.error
    assert pair.ours.shapes == pair.django.shapes
    assert pair.ours.rows == pair.django.rows


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_a_committed_write_opens_django_s_transactions(write_env, name):
    # when: both sides commit
    pair = await compare(name, mode="committed")
    # then: BEGIN / COMMIT / ROLLBACK included
    assert pair.ours.shapes == pair.django.shapes


@pytest.mark.parametrize("name", CHANGING)
async def test_the_cases_change_rows(write_env, name):
    # when
    pair = await compare(name)
    # then: the comparisons are not vacuous
    assert pair.changed is True

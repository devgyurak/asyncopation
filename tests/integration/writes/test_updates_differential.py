"""`aupdate()`, `abulk_update()`, `aget_or_create()` and `aupdate_or_create()` beside Django's sync methods
(#21, ADR-0014 Decision 12)."""

import pytest

from tests.support.writes.live import compare_build
from tests.support.writes.updates import (
    UPDATE_CASE_NAMES,
    UPDATE_CASES,
    UPDATE_CHANGING,
    UPDATE_STATEMENT_CASES,
)


@pytest.mark.parametrize("name", UPDATE_CASE_NAMES)
async def test_an_update_matches_django(write_env, name):
    # when
    pair = await compare_build(UPDATE_CASES[name])
    # then
    assert pair.ours.error == pair.django.error
    assert pair.ours.result == pair.django.result
    assert pair.ours.instances == pair.django.instances
    assert pair.ours.rows == pair.django.rows


@pytest.mark.parametrize("name", UPDATE_CASE_NAMES)
async def test_an_update_sends_django_s_signals(write_env, name):
    # when
    pair = await compare_build(UPDATE_CASES[name], receivers=True)
    # then
    assert pair.ours.calls == pair.django.calls


@pytest.mark.parametrize("name", UPDATE_STATEMENT_CASES)
async def test_an_update_in_a_block_runs_django_s_statements(write_env, name):
    # when
    pair = await compare_build(UPDATE_CASES[name], mode="in-block")
    # then
    assert pair.ours.error == pair.django.error
    assert pair.ours.shapes == pair.django.shapes
    assert pair.ours.rows == pair.django.rows


@pytest.mark.parametrize("name", UPDATE_STATEMENT_CASES)
async def test_a_committed_update_opens_django_s_transactions(write_env, name):
    # when: both sides commit
    pair = await compare_build(UPDATE_CASES[name], mode="committed")
    # then: BEGIN / COMMIT / ROLLBACK included
    assert pair.ours.shapes == pair.django.shapes


@pytest.mark.parametrize("name", UPDATE_CHANGING)
async def test_the_update_cases_change_rows(write_env, name):
    # when
    pair = await compare_build(UPDATE_CASES[name])
    # then: the comparisons are not vacuous
    assert pair.changed is True

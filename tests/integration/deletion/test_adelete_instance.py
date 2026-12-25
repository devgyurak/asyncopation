"""`adelete(obj)` beside Django's `obj.delete()` (ADR-0013 Decisions 1 and 9): counts, rows, errors,
signals, the instance itself afterwards, and the statements."""

import pytest

from tests.support.deletion.live import (
    INSTANCE_CASE_NAMES,
    INSTANCE_ERRORS,
    compare_instance,
)


@pytest.mark.parametrize("receivers", [False, True], ids=["no-receivers", "receivers"])
@pytest.mark.parametrize("name", INSTANCE_CASE_NAMES)
async def test_adelete_of_an_instance_matches_django(delete_env, name, receivers):
    # when
    pair = await compare_instance(name, receivers=receivers)
    # then
    assert (pair.ours.result, pair.ours.error) == (pair.django.result, pair.django.error)
    assert pair.ours.rows == pair.django.rows
    assert pair.ours.target_after == pair.django.target_after


@pytest.mark.parametrize("name", INSTANCE_CASE_NAMES)
async def test_adelete_of_an_instance_sends_django_s_signals(delete_env, name):
    # when
    pair = await compare_instance(name, receivers=True)
    # then: `origin` is the instance
    assert pair.ours.calls == pair.django.calls
    assert pair.ours.pks_after == pair.django.pks_after


@pytest.mark.parametrize("name", INSTANCE_CASE_NAMES)
async def test_adelete_of_an_instance_runs_django_s_statements(delete_env, name):
    # when: both sides inside a block
    pair = await compare_instance(name, mode="in-block")
    # then
    assert pair.ours.rows == pair.django.rows
    assert sorted(pair.ours.shapes) == sorted(pair.django.shapes)


@pytest.mark.parametrize("name", sorted(set(INSTANCE_CASE_NAMES) - set(INSTANCE_ERRORS)))
async def test_the_instance_cases_change_rows(delete_env, name):
    # when
    pair = await compare_instance(name)
    # then: the comparisons are not vacuous
    assert pair.changed is True

"""The fetch cores of `afetch()` against Django's `fetch_one` / `fetch_many` (ADR-0007 and
ADR-0010 Validation): forward foreign key, forward one-to-one (the MTI parent link, built from the
child's columns or queried when a parent field is deferred), reverse one-to-one and the deferred
field (`refresh_from_db`'s subset and the batched `in_bulk`), on the sync
runner and on `run_scopeless_core`: the same caches, modes and peers of the loaded objects (named
`FETCH_RAISE_PEERS` on Django's side, Decision 3), errors (with the caches they leave), statements
and query counts (#9)."""

import pytest

from tests.support.fetch_trio import (
    CASE_NAMES,
    CASE_RUNNERS,
    EXPECTED_STATEMENTS,
    fetch_trio,
    runner_side,
)


@pytest.mark.parametrize(("name", "runner"), CASE_RUNNERS)
async def test_the_fetch_cores_match_django(async_env, name, runner):
    # when
    trio = await fetch_trio(name)
    # then
    assert runner_side(trio, runner).outcome == trio.django


@pytest.mark.parametrize(("name", "runner"), CASE_RUNNERS)
async def test_the_fetch_cores_run_django_s_statements(async_env, name, runner):
    # when
    trio = await fetch_trio(name)
    # then: the same SQL and parameters, and as many queries per alias (#9)
    assert runner_side(trio, runner).statements == trio.django_statements
    assert runner_side(trio, runner).queries == trio.django_queries


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_django_runs_the_expected_statements_in_each_case(async_env, name):
    # when
    trio = await fetch_trio(name)
    # then: one query for a relation to load, none for an MTI parent built from columns
    assert len(trio.django_statements) == EXPECTED_STATEMENTS[name]
    assert trio.django_queries == (("default", EXPECTED_STATEMENTS[name]),)

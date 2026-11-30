"""The fetch cores of `afetch()` against Django's `fetch_one` / `fetch_many` (ADR-0007 and
ADR-0010 Validation): forward foreign key, forward one-to-one (the MTI parent link, built from the
child's columns or queried when a parent field is deferred) and reverse one-to-one, on the sync
runner and on `run_scopeless_core`: the same caches, modes and peers of the loaded objects (named
`FETCH_RAISE_PEERS` on Django's side, Decision 3), errors and statements."""

import pytest

from tests.support.fetch_trio import CASE_NAMES, fetch_trio


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_the_fetch_cores_on_both_runners_match_django(async_env, name):
    # when
    trio = await fetch_trio(name)
    # then
    assert trio.sync_runner == trio.django
    assert trio.async_runner == trio.django


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_the_fetch_cores_on_both_runners_run_django_s_statements(async_env, name):
    # when
    trio = await fetch_trio(name)
    # then
    assert trio.sync_statements == trio.django_statements
    assert trio.async_statements == trio.django_statements

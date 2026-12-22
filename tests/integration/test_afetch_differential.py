"""`await afetch(obj, name)` against Django's `getattr(obj, name)` (ADR-0010 Decision 2): forward
foreign keys, forward one-to-ones (the MTI parent link included), reverse one-to-ones, generic
foreign keys (on a warm and a cold ContentType cache) and deferred fields (with the nested loads of a relation's deferred key), under
`AFETCH_PEERS` / `FETCH_PEERS` and `AFETCH_ONE` / `FETCH_ONE`. The outcome (value and type, or the
exception's type and message), the state of every parent and peer, the statements and the query
counts (#9) must be the same; every object `afetch()` loads is `FETCH_RAISE_PEERS` (Decision 3)."""

import pytest
from django.db.models import FETCH_ONE  # ty: ignore[missing-module-member] - missing from django-types

from tests.support.afetch_differential import (
    CASE_NAMES,
    DJANGO_MODES,
    EXPECTED_STATEMENTS,
    FETCH_ONE_TRACKING,
    GENERIC_CASE_NAMES,
    afetch_differential,
    django_read,
    without_peers,
)


@pytest.mark.parametrize("mode", ["peers", "one"])
@pytest.mark.parametrize("name", CASE_NAMES)
async def test_afetch_returns_or_raises_what_attribute_access_does(async_env, name, mode):
    # when
    differential = await afetch_differential(name, mode)
    # then
    assert differential.afetch.outcome == differential.django.outcome


@pytest.mark.parametrize("mode", ["peers", "one"])
@pytest.mark.parametrize("name", CASE_NAMES)
async def test_afetch_leaves_every_parent_and_peer_as_attribute_access_does(async_env, name, mode):
    # when
    differential = await afetch_differential(name, mode)
    # then
    assert differential.afetch.state == differential.django.state


@pytest.mark.parametrize("mode", ["peers", "one"])
@pytest.mark.parametrize("name", CASE_NAMES)
async def test_afetch_runs_the_statements_attribute_access_runs(async_env, name, mode):
    # when
    differential = await afetch_differential(name, mode)
    # then: the same SQL and parameters, and as many queries per alias (#9)
    assert differential.afetch.statements == differential.django.statements
    assert differential.afetch.queries == differential.django.queries


@pytest.mark.parametrize("mode", ["peers", "one"])
@pytest.mark.parametrize("name", CASE_NAMES)
async def test_attribute_access_runs_the_expected_statements_in_each_case(async_env, name, mode):
    # when
    django = await django_read(name, DJANGO_MODES[mode])
    # then: one query for a relation to load, none for one answered without a query
    assert len(django.statements) == EXPECTED_STATEMENTS[(name, mode)]
    assert django.queries == (("default", EXPECTED_STATEMENTS[(name, mode)]),)


@pytest.mark.parametrize("mode", ["peers", "one"])
@pytest.mark.parametrize("name", GENERIC_CASE_NAMES)
async def test_afetch_leaves_the_content_type_cache_as_attribute_access_does(async_env, name, mode):
    # when
    differential = await afetch_differential(name, mode)
    # then: the same rows cached, so the next plain read runs what it would after Django's
    assert differential.afetch.content_types == differential.django.content_types


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_fetch_one_tracking_matches_fetch_one(async_env, name):
    # when: the self-check of the Django mode `AFETCH_ONE` is compared with
    tracking, plain = (
        await django_read(name, FETCH_ONE_TRACKING),
        await django_read(name, FETCH_ONE),
    )
    # then: the same loads, only the peers lists differ
    assert without_peers(tracking) == without_peers(plain)

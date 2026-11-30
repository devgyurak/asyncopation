"""The single-level prefetch core against Django's `prefetch_related_objects` (ADR-0007 and
ADR-0010 Validation): the same instances, relation caches, fetch modes and peers of the loaded
objects, errors and statements from Django, from the core on the sync runner and from the core on
`run_scopeless_core`. Cases that query need the asyncmy driver on MySQL / MariaDB (#70); the ones
that fail or stop before any I/O pass on every backend."""

import pytest

from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.prefetch_trio import CASE_NAMES, batch_size_trio, evaluate_trio, prefetch_trio


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_the_prefetch_core_on_both_runners_matches_django(async_env, name):
    # when
    trio = await prefetch_trio(name)
    # then
    assert trio.sync_runner == trio.django
    assert trio.async_runner == trio.django


@pytest.mark.parametrize("name", CASE_NAMES)
async def test_the_prefetch_core_on_both_runners_runs_django_s_statements(async_env, name):
    # when
    trio = await prefetch_trio(name)
    # then
    assert trio.sync_statements == trio.django_statements
    assert trio.async_statements == trio.django_statements


@XFAIL_UNTIL_ASYNCMY
@pytest.mark.parametrize("name", ["book-pk", "two-fields", "no-field"])
@pytest.mark.parametrize("count", [1, 70_000])
async def test_a_batch_size_request_is_answered_like_django_on_both_runners(async_env, name, count):
    # when
    trio = await batch_size_trio(name, count)
    # then
    assert trio.sync_runner == trio.django
    assert trio.async_runner == trio.django


@XFAIL_UNTIL_ASYNCMY
@pytest.mark.parametrize(
    "name", ["instances", "values", "values-list", "values-list-flat", "empty"]
)
async def test_an_evaluate_request_is_answered_like_django_on_both_runners(async_env, name):
    # when
    trio = await evaluate_trio(name)
    # then
    assert trio.sync_runner == trio.django
    assert trio.async_runner == trio.django

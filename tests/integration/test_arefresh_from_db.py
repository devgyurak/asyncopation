"""`arefresh_from_db()` beside Django's `refresh_from_db()` (ADR-0019): the values and the relation caches of
the instance, the error and the statements."""

import pytest

from tests.support.refresh import (
    CASE_NAMES,
    RAISING,
    compare,
    error_of_an_unknown_alias,
    from_an_aq_queryset,
    from_the_async_manager,
    locking_in_a_block,
)


@pytest.mark.parametrize("how", ["function", "method"])
@pytest.mark.parametrize("name", CASE_NAMES)
async def test_a_refresh_matches_django(async_env, name, how):
    # when
    django_s, ours = await compare(name, how)
    # then
    assert ours == django_s


@pytest.mark.parametrize(("name", "error"), RAISING.items())
async def test_the_cases_that_raise(async_env, name, error):
    # when
    django_s, _ours = await compare(name, "function")
    # then
    assert django_s.error is not None
    assert django_s.error[0] == error


@pytest.mark.parametrize("name", sorted(set(CASE_NAMES) - set(RAISING)))
async def test_the_other_cases_do_not(async_env, name):
    # when
    django_s, _ours = await compare(name, "function")
    # then: the comparison is not one of two errors
    assert django_s.error is None


async def test_the_source_may_be_an_aq_queryset(async_env):
    # when
    title, raises_on_lazy_access = await from_an_aq_queryset()
    # then
    assert (title, raises_on_lazy_access) == ("book-0", True)


@pytest.mark.parametrize("how", ["function", "method"])
async def test_an_unknown_alias_raises_as_in_django(async_env, how):
    # when
    django_s, ours = await error_of_an_unknown_alias(how)
    # then
    assert django_s is not None
    assert ours == django_s


async def test_the_source_may_be_the_async_manager(async_env):
    # when
    title = await from_the_async_manager()
    # then
    assert title == "book-0"


async def test_the_source_may_lock_the_row(async_env):
    # when
    title, locked = await locking_in_a_block()
    # then
    assert (title, locked) == ("book-0", True)

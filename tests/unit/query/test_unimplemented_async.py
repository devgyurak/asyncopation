"""Every async method of Django's QuerySet is implemented; one that a later Django adds raises
NotImplementedError and never falls through to Django's `sync_to_async` (which would silently hop to a thread)."""

import pytest

from asyncopation import aq
from asyncopation.query.queryset import _DJANGO_COROUTINES
from tests.support.aq_wrapper import call_named, fresh_books, unimplemented_async_names


def test_a_coroutine_that_django_adds_raises_not_implemented(no_sql, django_adds_anew):
    # given
    wrapper = aq(fresh_books())
    # when / then
    with pytest.raises(NotImplementedError, match=r"anew\(\) is not implemented yet"):
        call_named(wrapper, "anew")


def test_every_coroutine_of_django_is_implemented():
    # when
    names = unimplemented_async_names()
    # then
    assert names == []


def test_the_scan_of_django_s_methods_covers_async_generators():
    # when / then: a new one in Django is refused, not run on `sync_to_async`
    assert "aiterator" in _DJANGO_COROUTINES


def test_raw_raises_not_implemented_instead_of_returning_an_unwrapped_queryset(no_sql):
    # given
    wrapper = aq(fresh_books())
    # when / then
    with pytest.raises(NotImplementedError, match="RawQuerySet"):
        wrapper.raw("SELECT 1")

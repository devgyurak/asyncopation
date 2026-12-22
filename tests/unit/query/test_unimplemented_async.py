"""Async methods that are not implemented yet raise NotImplementedError and never fall through
to Django's `sync_to_async` (which would silently hop to a thread)."""

import pytest

from asyncopation import aq
from asyncopation.query.queryset import _DJANGO_COROUTINES
from tests.support.aq_wrapper import call_named, fresh_books, unimplemented_async_names


@pytest.mark.parametrize("name", unimplemented_async_names())
def test_unimplemented_async_method_raises_not_implemented(no_sql, no_thread_hop, name):
    # given
    wrapper = aq(fresh_books())
    # when / then
    with pytest.raises(NotImplementedError):
        call_named(wrapper, name)


def test_acreate_raises_not_implemented_without_a_thread_hop(no_sql, no_thread_hop):
    # given
    wrapper = aq(fresh_books())
    # when / then
    with pytest.raises(NotImplementedError):
        wrapper.acreate(title="x")


def test_only_the_write_methods_are_unimplemented():
    # when
    names = unimplemented_async_names()
    # then: #20 and #21
    assert names == [
        "abulk_create",
        "abulk_update",
        "acreate",
        "aget_or_create",
        "aupdate",
        "aupdate_or_create",
    ]


def test_the_scan_of_django_s_methods_covers_async_generators():
    # when / then: a new one in Django is refused, not run on `sync_to_async`
    assert "aiterator" in _DJANGO_COROUTINES


def test_raw_raises_not_implemented_instead_of_returning_an_unwrapped_queryset(no_sql):
    # given
    wrapper = aq(fresh_books())
    # when / then
    with pytest.raises(NotImplementedError, match="RawQuerySet"):
        wrapper.raw("SELECT 1")

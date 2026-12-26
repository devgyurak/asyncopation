"""The part of the ported `ForwardManyToOneDescriptor.__get__` after `fetch()` (ADR-0010 Decision 9): the
cached value goes through the null check (Django 6.1.4, #37513)."""

import pytest

from asyncopation._django import fetch
from harness.catalog.models import Author, Book
from tests.support.afetch_unit import book_with_cached_author


def test_a_none_the_load_cached_for_a_non_null_key_raises():
    # given: what `fetch_many` caches for a dangling key
    fetcher, book = book_with_cached_author(None)
    # when / then
    with pytest.raises(Book.author.RelatedObjectDoesNotExist, match=r"^Book has no author\.$"):
        fetch.forward_after_fetch(fetcher, book)


def test_a_loaded_object_is_returned():
    # given
    author = Author(pk=99)
    fetcher, book = book_with_cached_author(author)
    # when
    value = fetch.forward_after_fetch(fetcher, book)
    # then
    assert value is author

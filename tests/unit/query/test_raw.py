"""`AsyncRawQuerySet` (#130, ADR-0022): what it refuses, and what it does without a database."""

from typing import Any

import pytest

from asyncopation import AsyncRawQuerySet, SyncEvaluationError, aq
from harness.catalog.models import Book
from tests.support.raw import BOOKS, REFUSED, own_raw_queryset, raw_books


@pytest.mark.parametrize("name", list(REFUSED))
def test_what_would_run_the_statement_synchronously_is_refused(no_sql, name):
    # when / then
    with pytest.raises(SyncEvaluationError, match="await alist"):
        REFUSED[name]()


def test_a_subclass_of_raw_queryset_is_refused(no_sql):
    # when / then
    with pytest.raises(NotImplementedError, match="OwnRawQuerySet"):
        aq(own_raw_queryset())


def test_wrapping_twice_is_wrapping_once(no_sql):
    # given
    books = raw_books()
    # when / then
    assert aq(books) is books


def test_wrapping_a_raw_queryset_leaves_it_untouched(no_sql):
    # given
    given: Any = Book.objects.raw(BOOKS)
    # when
    wrapped = aq(given)
    # then
    assert wrapped.queryset is not given
    assert given._result_cache is None


def test_it_tells_what_it_runs(no_sql):
    # when
    books = aq(Book.objects).raw("SELECT * FROM t WHERE id = %s", [7], {"a": "title"})
    # then
    assert isinstance(books, AsyncRawQuerySet)
    assert (books.model, books.db, books.raw_query) == (
        Book,
        "default",
        "SELECT * FROM t WHERE id = %s",
    )
    assert (books.params, books.translations) == ([7], {"a": "title"})
    assert repr(books) == "<AsyncRawQuerySet: SELECT * FROM t WHERE id = 7>"

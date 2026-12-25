"""`AsyncRawQuerySet` (#130, ADR-0022): what it refuses, and what it does without a database."""

from typing import Any

import pytest

from asyncopation import AsyncRawQuerySet, SyncEvaluationError, aq
from asyncopation.testing import ExecResult
from harness.catalog.models import Book
from tests.support.raw import (
    AS_A_VALUE,
    BOOKS,
    INTERCEPTORS,
    REFUSED,
    SUBCLASSES,
    after_a_cancellation,
    after_a_failed_prefetch,
    answered_with,
    in_two_tasks_of_a_block,
    intercepted,
    raw_books,
    raw_of_a_manager,
)


@pytest.mark.parametrize("name", list(REFUSED))
def test_what_would_run_the_statement_synchronously_is_refused(no_sql, name):
    # when / then
    with pytest.raises(SyncEvaluationError, match="await alist"):
        REFUSED[name]()


@pytest.mark.parametrize("name", list(SUBCLASSES))
def test_a_subclass_is_refused(no_sql, name):
    # when / then
    with pytest.raises(NotImplementedError, match=name):
        aq(SUBCLASSES[name]())


@pytest.mark.parametrize("unsafe", ["", "1"])
@pytest.mark.parametrize("name", list(AS_A_VALUE))
def test_a_raw_query_as_the_value_of_a_lookup_never_runs(no_sql, monkeypatch, name, unsafe):
    # given
    monkeypatch.setenv("DJANGO_ALLOW_ASYNC_UNSAFE", unsafe)
    # when / then
    with pytest.raises(SyncEvaluationError, match="await alist"):
        AS_A_VALUE[name]()


def test_the_raw_of_a_manager_runs(no_sql):
    # when / then
    assert raw_of_a_manager().raw_query == "SELECT 1 -- of the manager"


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


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        pytest.param(ExecResult(rowcount=1), "a statement that returns rows", id="no-rows"),
        pytest.param(ExecResult(rowcount=1, rows=[(1, "a")]), "ExecResult.columns", id="no-names"),
    ],
)
async def test_an_answer_without_rows_or_without_names_says_which(compile_env, answer, message):
    # when / then
    assert message in await answered_with(compile_env, answer)


@pytest.mark.parametrize("name", list(INTERCEPTORS))
async def test_an_interceptor_passes_or_answers_a_raw_query(compile_env, name):
    # when / then
    assert await intercepted(compile_env, name) == ["a", "b"]


async def test_a_failed_prefetch_leaves_the_query_unevaluated(compile_env, related_managers):
    # when / then
    assert await after_a_failed_prefetch(compile_env) == (True, ["a", "b"])


async def test_a_cancelled_call_leaves_no_rows(compile_env):
    # when / then
    assert await after_a_cancellation(compile_env) == (True, False, ["a", "b"])


async def test_other_tasks_of_a_block_are_refused(compile_env):
    # when / then
    assert await in_two_tasks_of_a_block(compile_env) == ["ConcurrentQueryError"] * 2

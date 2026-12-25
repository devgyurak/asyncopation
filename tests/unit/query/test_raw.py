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
    after_a_cancelled_prefetch,
    after_a_failed_prefetch,
    answered_with,
    in_a_prefetch,
    in_two_tasks_of_a_block,
    intercepted,
    of_a_filled_queryset,
    of_a_filled_queryset_with_a_lookup,
    of_a_from_db_override,
    on_an_unknown_alias,
    raw_books,
    raw_of_a_manager,
    two_at_once,
    two_at_once_with_a_lookup,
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
    assert repr(books) == "<AsyncRawQuerySet: SELECT * FROM t WHERE id = %s>"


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


async def test_after_a_failed_prefetch_only_the_lookups_run_again(compile_env, related_managers):
    # when / then
    assert await after_a_failed_prefetch(compile_env) == (True, ["a", "b"], 1)


async def test_a_cancelled_call_leaves_no_rows(compile_env):
    # when / then
    assert await after_a_cancellation(compile_env) == (True, False, ["a", "b"])


async def test_other_tasks_of_a_block_are_refused(compile_env):
    # when / then
    assert await in_two_tasks_of_a_block(compile_env) == ["ConcurrentQueryError"] * 2


async def test_a_queryset_that_has_its_rows_runs_nothing(compile_env):
    # when
    same_objects, untouched, statements = await of_a_filled_queryset(compile_env)
    # then: the list is a copy
    assert (same_objects, untouched, statements) == (True, True, 1)


async def test_rows_whose_lookups_did_not_run_get_them(compile_env, related_managers):
    # when / then
    assert await of_a_filled_queryset_with_a_lookup(compile_env) == [[], []]


async def test_two_calls_at_once_share_their_objects(compile_env):
    # when / then: each ran the statement (ADR-0022, Consequences)
    assert await two_at_once(compile_env) == (True, 2)


@pytest.mark.parametrize(
    ("name", "modes"),
    [
        ("without-the-mode", ["FetchRaisePeers"] * 2),
        ("none", [None] * 2),
        ("none-with-the-mode", [None] * 2),
    ],
)
async def test_a_from_db_override_builds_the_rows(compile_env, name, modes):
    # when / then
    assert await of_a_from_db_override(compile_env, name) == modes


async def test_an_unknown_database_is_named(compile_env):
    # when / then
    assert await on_an_unknown_alias() == "ConnectionDoesNotExist"


def test_django_refuses_it_as_the_queryset_of_a_prefetch(no_sql):
    # when / then: as it refuses a `RawQuerySet`
    with pytest.raises(ValueError, match="cannot use raw"):
        in_a_prefetch()


async def test_two_calls_at_once_both_answer_rows_with_their_lookups(compile_env, related_managers):
    # when / then: reading a relation that was not loaded would raise
    assert await two_at_once_with_a_lookup(compile_env) == [[0, 0], [0, 0]]


async def test_after_a_cancelled_prefetch_only_the_lookups_run_again(compile_env, related_managers):
    # when / then
    assert await after_a_cancelled_prefetch(compile_env) == (True, 1, [0, 0])

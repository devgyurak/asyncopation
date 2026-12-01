"""The `afetch()` test helpers fail at once, instead of waiting for the global timeout, when the
load ends before the statement they act on (tests/support/afetch_fields.py, afetch_unit.py)."""

import asyncio

import pytest

from asyncopation import AFETCH_ONE
from tests.support.afetch_fields import (
    author_rows,
    cancelled_during,
    handler_copy_of,
    keyless_books,
    read_during,
    rlinked_from_db,
    run_at,
    second_calls_end_at_once,
    title_rows,
    untitled_books,
    with_a_second_call,
)
from tests.support.afetch_unit import (
    afetch_ends_at_once,
    books,
    cancelled_run,
    entered_or_failed,
    nothing,
    two_gathered_afetches,
)


@pytest.mark.timeout(5)
async def test_run_at_fails_when_the_load_ends_before_its_statement(compile_env):
    # given: a one-statement load
    book = untitled_books(1)[0]
    # when / then
    with pytest.raises(AssertionError, match="ended before statement 2"):
        await run_at(compile_env, book, "title", 2, lambda: None, title_rows(1), mode=AFETCH_ONE)


@pytest.mark.timeout(5)
async def test_read_during_fails_when_the_load_ends_before_its_statement(compile_env):
    # given
    book = untitled_books(1)[0]
    # when / then
    with pytest.raises(AssertionError, match="ended before statement 2"):
        await read_during(
            compile_env, book, "title", 2, lambda: book.title, title_rows(1), mode=AFETCH_ONE
        )


@pytest.mark.timeout(5)
async def test_cancelled_during_fails_when_the_load_ends_before_its_statement(compile_env):
    # given
    book = untitled_books(1)[0]
    # when / then
    with pytest.raises(AssertionError, match="ended before statement 2"):
        await cancelled_during(compile_env, book, "title", 2, title_rows(1), mode=AFETCH_ONE)


@pytest.mark.timeout(5)
async def test_entered_or_failed_fails_when_a_task_ends_first():
    # given: a task that ends at once, an event nobody sets
    task = asyncio.ensure_future(nothing())
    # when / then: the waits of `with_a_second_call`, `cancelled_run` and `two_gathered_afetches`
    with pytest.raises(AssertionError, match="ended first"):
        await entered_or_failed([task], asyncio.Event().wait(), "ended first")


@pytest.mark.timeout(5)
async def test_entered_or_failed_cancels_the_tasks_still_pending():
    # given: one task that ends at once, one that never would
    done = asyncio.ensure_future(nothing())
    pending = asyncio.ensure_future(asyncio.Event().wait())
    # when
    with pytest.raises(AssertionError):
        await entered_or_failed([done, pending], asyncio.Event().wait(), "ended first")
    # then: not left blocked on the loop
    assert pending.cancelled()


@pytest.mark.timeout(5)
async def test_with_a_second_call_fails_when_the_load_has_one_statement(compile_env):
    # given: a one-statement load
    book = untitled_books(1)[0]
    # when / then
    with pytest.raises(AssertionError, match="ended before its second statement"):
        await with_a_second_call(compile_env, book, "title", title_rows(1), mode=AFETCH_ONE)


def test_the_post_init_handler_caches_a_copy_on_refresh_from_db_s_instance():
    # when: the instance `only("rsecond_ptr_id")` builds (`first_id` deferred)
    reloaded = rlinked_from_db()
    # then: the copy the covering write-back tests rely on
    assert handler_copy_of(reloaded) == "handler copy"


def test_the_post_init_handler_leaves_a_fully_built_instance_alone():
    # when
    built = rlinked_from_db(first_id=3)
    # then
    assert handler_copy_of(built) == "<missing>"


@pytest.mark.timeout(5)
async def test_with_a_second_call_fails_when_the_second_call_runs_no_statement(
    compile_env, monkeypatch
):
    # given: a two-statement load, and a second call that ends at once
    second_calls_end_at_once(monkeypatch)
    book = keyless_books(10)[0]
    # when / then: the failure raised in the first call's statement is re-raised
    with pytest.raises(AssertionError, match="the second afetch"):
        await with_a_second_call(
            compile_env, book, "author", [(1, 10)], author_rows(10), mode=AFETCH_ONE
        )


@pytest.mark.timeout(5)
async def test_cancelled_run_fails_when_the_load_runs_no_statement(compile_env):
    # given: a loaded field
    book = books(10)[0]
    # when / then
    with pytest.raises(AssertionError, match="ended before its statement"):
        await cancelled_run(compile_env, book, "title", AFETCH_ONE)


@pytest.mark.timeout(5)
async def test_two_gathered_afetches_fails_when_one_ends_before_both_are_in_flight(
    compile_env, monkeypatch
):
    # given
    afetch_ends_at_once(monkeypatch)
    # when / then
    with pytest.raises(AssertionError, match="ended before both were in flight"):
        await two_gathered_afetches(compile_env)

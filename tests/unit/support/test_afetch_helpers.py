"""The `afetch()` test helpers fail at once, instead of waiting for the global timeout, when the
load ends before the statement they act on (tests/support/afetch_fields.py, afetch_unit.py)."""

import asyncio

import pytest

from asyncopation import AFETCH_ONE
from tests.support.afetch_fields import (
    cancelled_during,
    read_during,
    run_at,
    title_rows,
    untitled_books,
)
from tests.support.afetch_unit import entered_or_failed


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


async def nothing() -> None:
    """A coroutine that ends at once."""


@pytest.mark.timeout(5)
async def test_entered_or_failed_fails_when_a_task_ends_first():
    # given: a task that ends at once, an event nobody sets
    task = asyncio.ensure_future(nothing())
    # when / then: the waits of `with_a_second_call`, `cancelled_run` and `two_gathered_afetches`
    with pytest.raises(AssertionError, match="ended first"):
        await entered_or_failed([task], asyncio.Event().wait(), "ended first")

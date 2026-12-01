"""`assert_num_queries(n)` (ADR-0005 Decision 7, issue #9): Django's `assertNumQueries` failure
message, and no assertion when the block raised."""

import pytest

from tests.support.capture.scenarios import (
    FORMS,
    SELECT,
    Boom,
    asserted,
    asserted_failing_block,
    asserted_on,
)

EVERY_FORM = pytest.mark.parametrize("form", FORMS)


@EVERY_FORM
@pytest.mark.parametrize(
    ("expected", "statements"),
    [(0, []), (1, ["fetch_all"]), (2, ["fetch_all", "execute"])],
    ids=["none", "one", "two"],
)
async def test_the_expected_number_of_queries_passes(execenv, form, expected, statements):
    # when
    run = await asserted(expected, statements, form)
    # then
    assert run.error is None


@EVERY_FORM
async def test_another_number_of_queries_raises_assertion_error(execenv, form):
    # when
    run = await asserted(1, ["fetch_all", "execute"], form)
    # then
    assert isinstance(run.error, AssertionError)


async def test_the_failure_message_has_the_format_of_django_assert_num_queries(execenv):
    # when
    run = await asserted(1, ["fetch_all", "execute"])
    # then
    assert str(run.error) == (
        "2 != 1 : 2 queries executed, 1 expected\n"
        "Captured queries were:\n"
        "1. SELECT 1\n"
        "2. UPDATE t SET x = 1"
    )


async def test_the_failure_message_without_queries_lists_none(execenv):
    # when
    run = await asserted(1, [])
    # then
    assert str(run.error) == "0 != 1 : 0 queries executed, 1 expected\nCaptured queries were:\n"


@EVERY_FORM
async def test_a_block_that_raises_propagates_its_own_exception_without_asserting(execenv, form):
    # when
    run = await asserted_failing_block(5, form)
    # then
    assert isinstance(run.error, Boom)


@EVERY_FORM
async def test_the_assertion_binds_the_capture_of_its_block(execenv, form):
    # when
    run = await asserted(1, ["fetch_all"], form)
    # then
    assert run.error is None
    assert run.bound is run.capture
    assert run.capture[0].sql == SELECT


async def test_the_assertion_passes_with_the_count_of_its_own_alias(execenv):
    # when: one statement runs on `default` and two on `other`
    run = await asserted_on("other", 2)
    # then
    assert run.error is None


@pytest.mark.parametrize("expected", [1, 3])
async def test_the_assertion_fails_with_another_count_than_its_own_alias(execenv, expected):
    # when: one statement runs on `default` and two on `other`
    run = await asserted_on("other", expected)
    # then
    assert isinstance(run.error, AssertionError)

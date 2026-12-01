"""The shape of `capture_queries()` / `assert_num_queries()` (ADR-0005 Decision 7, issue #9):
`with` and `async with`, single use, the sequence protocol of Django's `CaptureQueriesContext`,
argument checks, and the identity of finished and started events the capture relies on."""

import dataclasses

import pytest
from django.utils.connection import ConnectionDoesNotExist

from asyncopation.testing import CapturedQuery, assert_num_queries, capture_queries
from tests.support.capture.scenarios import (
    FORMS,
    SELECT,
    UPDATE,
    Boom,
    assign,
    entered_twice,
    event_pair,
    failing_block,
    field_names,
    misuse,
    nested,
    sqls_of,
    unconfigured_settings,
)


@pytest.mark.parametrize("nested", [False, True], ids=["after-exit", "while-entered"])
@pytest.mark.parametrize("first", FORMS)
@pytest.mark.parametrize("second", FORMS)
async def test_a_capture_entered_a_second_time_raises_runtime_error(execenv, first, second, nested):
    # when
    error = await entered_twice(first, second, nested=nested)
    # then
    assert isinstance(error, RuntimeError)


async def test_nested_captures_each_capture_their_own_block(execenv):
    # when
    outer, inner = await nested()
    # then
    assert sqls_of(outer) == [SELECT, UPDATE]
    assert sqls_of(inner) == [UPDATE]


@pytest.mark.parametrize("form", FORMS)
async def test_a_block_that_raises_keeps_the_statements_it_ran_and_propagates(execenv, form):
    # when
    run = await failing_block(form)
    # then
    assert isinstance(run.error, Boom)
    assert run.sqls == [SELECT]


async def test_a_capture_supports_negative_indexing(execenv):
    # given
    outer, _ = await nested()
    # when
    last = outer[-1]
    # then
    assert last.sql == UPDATE


async def test_a_capture_slice_is_a_list_of_entries(execenv):
    # given
    outer, _ = await nested()
    # when
    first = outer[0:1]
    # then
    assert first == [outer[0]]


async def test_captured_queries_lists_the_entries_in_start_order(execenv):
    # given
    outer, _ = await nested()
    # when
    captured = outer.captured_queries
    # then
    assert sqls_of(captured) == [SELECT, UPDATE]


async def test_captured_queries_is_a_copy(execenv):
    # given
    outer, _ = await nested()
    # when
    outer.captured_queries.clear()
    # then
    assert len(outer) == 2


async def test_a_captured_query_is_frozen(execenv):
    # given
    outer, _ = await nested()
    # when / then
    with pytest.raises(dataclasses.FrozenInstanceError):
        assign(outer[0], "sql", "changed")


def test_captured_query_has_the_documented_fields():
    # when
    names = field_names(CapturedQuery)
    # then
    assert names == ["sql", "params", "many", "rowcount", "error", "time"]


@pytest.mark.parametrize("value", [True, 1.0, "1", None])
async def test_assert_num_queries_rejects_a_count_that_is_not_an_int(execenv, value):
    # when / then
    with pytest.raises(TypeError):
        misuse(assert_num_queries, value)


async def test_assert_num_queries_rejects_a_negative_count(execenv):
    # when / then
    with pytest.raises(ValueError, match="-1"):
        assert_num_queries(-1)


async def test_assert_num_queries_takes_the_alias_by_keyword_only(execenv):
    # when / then
    with pytest.raises(TypeError):
        misuse(assert_num_queries, 1, "default")


@pytest.mark.parametrize(
    "make",
    [
        pytest.param(lambda: misuse(capture_queries, using=1), id="capture_queries"),
        pytest.param(lambda: misuse(assert_num_queries, 0, using=1), id="assert_num_queries"),
    ],
)
async def test_an_alias_that_is_not_a_string_raises_type_error(execenv, make):
    # when / then
    with pytest.raises(TypeError):
        make()


async def test_capture_queries_of_an_unknown_alias_raises_connection_does_not_exist(execenv):
    # when / then
    with pytest.raises(ConnectionDoesNotExist, match=r"The connection 'nope' doesn't exist\."):
        capture_queries(using="nope")


@pytest.mark.parametrize(
    "make",
    [lambda: capture_queries(using="missing"), lambda: assert_num_queries(0, using="missing")],
    ids=["capture_queries", "assert_num_queries"],
)
def test_the_alias_is_not_checked_while_settings_are_not_configured(monkeypatch, make):
    # given
    unconfigured_settings(monkeypatch)
    # when
    capture = make()
    # then
    assert repr(capture) == "<QueryCapture using='missing' queries=0>"


async def test_assert_num_queries_of_an_unknown_alias_raises_connection_does_not_exist(execenv):
    # when / then
    with pytest.raises(ConnectionDoesNotExist, match=r"The connection 'nope' doesn't exist\."):
        assert_num_queries(0, using="nope")


@pytest.mark.parametrize("params", [False, True], ids=["bare", "with-params"])
async def test_a_finished_event_shares_the_sql_params_and_queue_time_objects_of_its_start(
    execenv, params
):
    # when: the capture matches the two events by the identity of these objects
    pair = await event_pair(params=params)
    # then
    assert pair.finished.sql is pair.started.sql
    assert pair.finished.params is pair.started.params
    assert pair.finished.queue_time is pair.started.queue_time

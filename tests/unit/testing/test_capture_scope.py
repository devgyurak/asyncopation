"""The scope of `capture_queries()` (ADR-0005 Decision 7, issue #9): the task tree of the block,
not a connection; streams; and a capture frozen when its block exits."""

import pytest

from tests.support.capture.scenarios import (
    ENDINGS,
    FORMS,
    SELECT,
    UPDATE,
    after_the_block,
    ended,
    gathered,
    live_count,
    outside_then_inside,
    overlapping,
    parent_while_the_child_captures,
    released_together,
    rowcounts_of,
    sibling_capture,
    sqls_of,
    stream_closed,
    stream_open_when_the_block_raised,
)


async def test_a_capture_sees_the_statements_of_its_gather_children(execenv):
    # when
    run = await gathered()
    # then
    assert len(run.parent) == 4


async def test_a_capture_in_a_gather_child_sees_only_that_child(execenv):
    # when
    run = await gathered()
    # then
    assert sqls_of(run.child) == [SELECT]


async def test_a_capture_in_a_gather_child_does_not_see_its_sibling(execenv):
    # when
    capture = await sibling_capture()
    # then
    assert len(capture) == 1


async def test_statements_before_and_after_the_block_are_not_captured(execenv):
    # when
    capture = await outside_then_inside()
    # then
    assert sqls_of(capture) == [UPDATE]


async def test_the_count_is_live_inside_the_block(execenv):
    # when
    inside = await live_count()
    # then
    assert inside == 1


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("raised", [False, True], ids=["returned", "raised"])
async def test_a_statement_after_the_block_is_not_captured(execenv, raised, form):
    # when
    capture, at_exit = await after_the_block(form, raised=raised)
    # then
    assert len(capture) == at_exit == 1


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("ending", ENDINGS)
async def test_the_capture_stops_observing_when_its_block_exits(execenv, ending, form):
    # when
    run = await ended(ending, form)
    # then: one scoped observer inside the block, none left in the task's context after it
    assert len(run.observers_inside) == 1
    assert run.observers_after == ()


async def test_a_capture_in_a_child_task_does_not_see_its_parent_running_meanwhile(execenv):
    # when
    capture = await parent_while_the_child_captures()
    # then
    assert sqls_of(capture) == [SELECT]


@pytest.mark.parametrize("form", FORMS)
async def test_a_stream_open_when_the_block_raised_stays_unfinished_after_it_closes(execenv, form):
    # when
    run = await stream_open_when_the_block_raised(form)
    # then
    assert len(run.capture) == 1
    assert run.capture[0].time is None
    assert run.capture[0].rowcount is None


@pytest.mark.parametrize("form", FORMS)
async def test_a_stream_closed_inside_the_block_is_captured_once_with_its_rows(execenv, form):
    # when
    run = await stream_closed("inside", form)
    # then
    assert len(run.capture) == 1
    assert run.rowcount_at_exit == 1
    assert run.time_at_exit is not None


@pytest.mark.parametrize("form", FORMS)
async def test_a_stream_still_open_when_the_block_exits_is_captured_once(execenv, form):
    # when
    run = await stream_closed("after", form)
    # then
    assert len(run.capture) == 1
    assert run.time_at_exit is None
    assert run.rowcount_at_exit is None


@pytest.mark.parametrize("form", FORMS)
async def test_a_stream_closed_after_the_block_leaves_its_entry_unfinished(execenv, form):
    # when
    run = await stream_closed("after", form)
    # then
    assert run.capture[0].time is None
    assert run.capture[0].rowcount is None


async def test_overlapping_statements_with_the_same_sql_keep_their_own_rowcount(execenv):
    # when
    capture = await overlapping(execenv)
    # then: the first one started first and read one row; the second read three
    assert rowcounts_of(capture) == [1, 3]


async def test_overlapping_statements_finishing_in_start_order_keep_their_own_rowcount(execenv):
    # when
    capture = await released_together(execenv)
    # then
    assert rowcounts_of(capture) == [1, 2, 3]

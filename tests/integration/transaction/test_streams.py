"""Streams inside `async_atomic` blocks (ADR-0011 Decision 3): a stream left open when a block
exits is closed first and the block commits; reading it afterwards raises; `on_commit` is accepted
while a stream is open."""

import pytest

from asyncopation import ConcurrentQueryError
from tests.support.backends import XFAIL_UNTIL_ASYNCMY
from tests.support.transaction.live_streams import on_commit_while_stream_open, stream_open_at_exit

pytestmark = XFAIL_UNTIL_ASYNCMY

LEVELS = pytest.mark.parametrize("level", ["outermost", "nested", "nested-nosp"])


@LEVELS
async def test_a_block_exiting_with_an_open_stream_commits(table, level):
    # when
    outcome = await stream_open_at_exit(table, level=level)
    # then
    assert outcome.block_error is None
    assert outcome.rows == ["a", "b"]


@LEVELS
async def test_the_stream_was_read_before_the_block_exited(table, level):
    # when
    outcome = await stream_open_at_exit(table, level=level)
    # then
    assert outcome.first_chunk == [("a",)]


@LEVELS
async def test_reading_a_stream_closed_by_the_block_exit_raises(table, level):
    # when
    outcome = await stream_open_at_exit(table, level=level)
    # then
    assert isinstance(outcome.read_after, ConcurrentQueryError)


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        pytest.param("outermost", ["BEGIN", "COMMIT"], id="outermost"),
        pytest.param(
            "nested",
            ["BEGIN", "SAVEPOINT sp1", "RELEASE SAVEPOINT sp1", "COMMIT"],
            id="nested",
        ),
        pytest.param("nested-nosp", ["BEGIN", "COMMIT"], id="nested-nosp"),
    ],
)
async def test_a_block_left_with_an_open_stream_sends_its_closing_statements(
    table, level, expected
):
    # when
    outcome = await stream_open_at_exit(table, level=level)
    # then
    assert outcome.controls == expected


@LEVELS
async def test_a_block_exiting_with_an_open_stream_returns_the_pool_to_its_baseline(table, level):
    # when
    outcome = await stream_open_at_exit(table, level=level)
    # then
    assert outcome.first_chunk == [("a",)]  # the stream was open inside the block
    assert outcome.pool_after == outcome.pool_before


async def test_on_commit_while_a_stream_is_open_registers_the_hook(table):
    # when
    outcome = await on_commit_while_stream_open(table)
    # then
    assert (outcome.hook_error, outcome.block_error) == (None, None)
    assert outcome.ran == ["hook"]


async def test_a_block_registering_a_hook_while_streaming_commits(table):
    # when
    outcome = await on_commit_while_stream_open(table)
    # then
    assert outcome.rows == ["a", "b"]

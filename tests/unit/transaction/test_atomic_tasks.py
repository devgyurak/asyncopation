"""Work inside a block stays in the task that opened it (ADR-0001, ADR-0011 Consequences): a
`gather` child that queries, nests a block or calls `on_commit` gets `ConcurrentQueryError`."""

import pytest

from asyncopation import ConcurrentQueryError
from tests.support.transaction.unit_atomic import (
    child_on_commit_after_the_block,
    child_use_inside_a_block,
)


@pytest.mark.parametrize("what", ["query", "nested_block", "on_commit"])
async def test_a_gather_child_inside_a_block_raises_concurrent_query_error(execenv, what):
    # when
    error = await child_use_inside_a_block(execenv, what)
    # then
    assert type(error) is ConcurrentQueryError


async def test_a_child_on_commit_after_the_block_exited_raises_concurrent_query_error(execenv):
    # when
    error = await child_on_commit_after_the_block(execenv)
    # then
    assert type(error) is ConcurrentQueryError

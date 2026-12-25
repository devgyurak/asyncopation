"""A pin opened inside an async generator serves the iterating task only while that generator runs
(ADR-0001 Decision 3 amendment, ADR-0011 Decision 5): after `async for ... break` the task cannot
use the block's connection until the generator is closed; a block opened through
`contextlib.asynccontextmanager` is not guarded."""

import pytest

from asyncopation import ConcurrentQueryError
from asyncopation.connection.executor import _SUSPENDED_HOLDER_MESSAGE
from tests.support.transaction.unit_generator import (
    async_context_manager_inside_an_iterated_generator,
    block_opened_in_an_async_context_manager,
    eager_task_created_inside_a_generator,
    loop_body_inside_an_enclosing_block,
    shared_holder_closed_in_another_task,
    statement_after_the_generator_was_closed,
    statements_inside_the_generator_between_yields,
    use_after_a_broken_async_for,
    use_in_an_outer_generator_over_an_inner_holder,
    use_inside_the_async_for_body,
)

USES = pytest.mark.parametrize("what", ["statement", "stream", "block", "on_commit"])


@USES
async def test_a_use_after_a_broken_async_for_raises_the_suspended_holder_error(execenv, what):
    # when
    after = await use_after_a_broken_async_for(execenv, what)
    # then
    assert type(after.error) is ConcurrentQueryError
    assert str(after.error) == _SUSPENDED_HOLDER_MESSAGE
    assert "contextlib.aclosing" in str(after.error)


@USES
async def test_a_refused_use_after_a_broken_async_for_sends_nothing(execenv, what):
    # when
    after = await use_after_a_broken_async_for(execenv, what)
    # then: no statement, no SAVEPOINT - only the generator's BEGIN
    assert after.kinds_before_close == ["begin"]


async def test_an_on_commit_refused_after_a_broken_async_for_never_runs(execenv):
    # when
    after = await use_after_a_broken_async_for(execenv, "on_commit")
    # then: closing the generator rolls back, so the hook was neither registered nor run
    assert after.ran == []
    assert after.kinds_after_close == ["begin", "rollback"]


@USES
async def test_closing_the_generator_after_a_refused_use_returns_its_pin(execenv, what):
    # when
    after = await use_after_a_broken_async_for(execenv, what)
    # then
    assert after.in_flight == 0


async def test_a_block_opened_in_an_async_context_manager_is_not_guarded(execenv):
    # when
    unguarded = await block_opened_in_an_async_context_manager(execenv)
    # then
    assert unguarded.error is None
    assert unguarded.kinds == ["begin", "execute", "commit"]
    assert unguarded.in_flight == 0


async def test_statements_inside_the_generator_between_yields_are_not_guarded(execenv):
    # when
    unguarded = await statements_inside_the_generator_between_yields(execenv)
    # then
    assert unguarded.error is None
    assert unguarded.kinds == ["begin", "execute", "execute", "commit"]


async def test_an_async_context_manager_inside_an_iterated_generator_is_usable_while_it_runs(
    execenv,
):
    # when
    unguarded = await async_context_manager_inside_an_iterated_generator(execenv)
    # then
    assert unguarded.error is None
    assert unguarded.kinds == ["begin", "execute", "execute", "commit"]


@pytest.mark.parametrize("how", ["aclosing", "aclose"])
async def test_after_the_generator_was_closed_the_task_borrows_again(execenv, how):
    # when
    after = await statement_after_the_generator_was_closed(execenv, how)
    # then: the generator's block rolled back; the statement ran on a new borrow (autocommit)
    assert after.error is None
    assert after.kinds == ["begin", "rollback", "fetch_all"]
    assert (after.borrows, after.in_flight) == (2, 0)


@USES
async def test_a_use_inside_the_async_for_body_raises_the_suspended_holder_error(execenv, what):
    # when: a divergence from sync Django - the loop body runs while the generator is suspended
    inside = await use_inside_the_async_for_body(execenv, what)
    # then
    assert type(inside.error) is ConcurrentQueryError
    assert str(inside.error) == _SUSPENDED_HOLDER_MESSAGE


@USES
async def test_a_refused_use_inside_the_async_for_body_sends_nothing(execenv, what):
    # when
    inside = await use_inside_the_async_for_body(execenv, what)
    # then: aclosing() closed the generator, so its block rolled back; nothing else was sent
    assert inside.kinds == ["begin", "rollback"]
    assert (inside.ran, inside.in_flight) == ([], 0)


@USES
async def test_an_outer_generator_cannot_use_the_pin_of_a_suspended_inner_holder(execenv, what):
    # when
    nested = await use_in_an_outer_generator_over_an_inner_holder(execenv, what)
    # then
    assert type(nested.outer_use) is ConcurrentQueryError
    assert str(nested.outer_use) == _SUSPENDED_HOLDER_MESSAGE


@USES
async def test_the_inner_holder_uses_its_pin_while_it_runs_under_an_outer_generator(execenv, what):
    # when
    nested = await use_in_an_outer_generator_over_an_inner_holder(execenv, what)
    # then: the inner generator's statement ran and its block committed
    assert nested.error is None
    assert nested.kinds == ["begin", "execute", "commit"]
    assert (nested.ran, nested.in_flight) == ([], 0)


async def test_a_shared_holder_refused_in_another_task_leaves_its_pin_unusable_for_good(execenv):
    # when: the generator's frame ended in the refused exit; the owner task is still alive
    gone = await shared_holder_closed_in_another_task(execenv)
    # then: refused, and the open pin refuses the owner even after gc (no frame identity reuse)
    assert type(gone.refused) is RuntimeError
    assert "contextlib.aclosing" in str(gone.refused)
    assert type(gone.use) is ConcurrentQueryError
    assert str(gone.use) == _SUSPENDED_HOLDER_MESSAGE


async def test_a_pin_whose_holder_is_gone_sends_nothing_and_is_returned_with_its_owner(execenv):
    # when
    gone = await shared_holder_closed_in_another_task(execenv)
    # then: the first block committed; the generator's BEGIN is never committed
    assert gone.logged == ["begin", "commit", "begin", "rollback"]
    assert gone.settled is True


async def test_an_eager_task_created_inside_a_generator_opens_and_commits_its_own_block(execenv):
    # when: asyncio.eager_task_factory runs the task's first step inside the generator's frame
    eager = await eager_task_created_inside_a_generator(execenv)
    # then: the generator is not the holder of the task's pin
    assert (eager.error, eager.child_error) == (None, None)
    assert eager.logged == [
        ("fetch_all", "SELECT 1"),
        ("begin", None),
        ("execute", "INSERT eager"),
        ("commit", None),
    ]
    assert eager.in_flight == 0


async def test_a_loop_body_inside_an_enclosing_block_uses_the_alias_and_commits(execenv):
    # when: the documented workaround - an outer block around the loop, the generator closed
    outcome = await loop_body_inside_an_enclosing_block(execenv)
    # then: the generator's block is a savepoint; every write runs; the outer block commits
    assert outcome.error is None
    assert outcome.kinds == [
        "begin",
        "savepoint",
        "execute",
        "execute",
        "release_savepoint",
        "commit",
    ]
    assert outcome.in_flight == 0

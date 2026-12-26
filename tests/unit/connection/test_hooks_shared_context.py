"""A scoped registration survives a Context write-back (#97, ADR-0005 Decision 6): coroutines may
share one Context (the async receivers of one `Signal.asend`), and code that copies it and writes the
copy back (a nested `asend`, `sync_to_async`) must not drop a sibling's `observe()`,
`intercept()` or `capture_queries()` block."""

import pytest

from tests.support.executors.context_writers import PARALLEL_RECEIVERS, WRITERS
from tests.support.hooks.shared_context import (
    AFTER,
    KINDS,
    child_after_a_write_back,
    empty_context_after_a_write_back,
    empty_context_inside_a_block,
    exited_before_a_write_back,
    in_another_context_of_the_task,
    interceptor_order_after_a_write_back,
    interceptor_order_with_a_block_entered_after_the_write_back,
    observed_without_a_loop,
    receiver_after_a_write_back,
    receivers_of_one_send,
    registration_under_a_reused_id,
    registrations_kept,
    statement_after_a_write_back,
)

WRITER = pytest.mark.parametrize("writer", WRITERS)
KIND = pytest.mark.parametrize("kind", KINDS)


@WRITER
@KIND
async def test_a_block_sees_the_statement_after_a_sibling_s_write_back(execenv, writer, kind):
    # when
    sqls = await statement_after_a_write_back(writer, kind)
    # then
    assert sqls == [AFTER]


@PARALLEL_RECEIVERS
@KIND
async def test_a_receiver_s_block_survives_a_nested_send_of_another_receiver(execenv, kind):
    # when
    sqls = await receivers_of_one_send(kind)
    # then
    assert sqls == [AFTER]


@WRITER
async def test_a_child_started_after_the_owner_s_next_statement_is_observed(execenv, writer):
    # when
    sqls = await child_after_a_write_back(writer)
    # then: the statement put the registration back into the Context the child copies
    assert sqls == [AFTER, "SELECT 'child'"]


@WRITER
async def test_interceptors_keep_their_order_after_a_write_back(execenv, writer):
    # when
    order = await interceptor_order_after_a_write_back(writer)
    # then
    assert order == ["inherited", "outer", "inner"]


@WRITER
async def test_a_dropped_interceptor_is_put_back_outside_a_newer_one(execenv, writer):
    # when
    order = await interceptor_order_with_a_block_entered_after_the_write_back(writer)
    # then
    assert order == ["outer", "inner"]


@WRITER
async def test_a_block_that_exited_is_not_revived_by_a_write_back(execenv, writer):
    # when
    sqls, kept = await exited_before_a_write_back(writer)
    # then
    assert sqls == []
    assert kept == 0


@pytest.mark.parametrize("how", ["exit", "exit in another task", "abandoned"])
async def test_no_registration_is_kept_once_its_block_ended(execenv, how):
    # when
    kept = await registrations_kept(how)
    # then
    assert kept == 0


@WRITER
async def test_a_receiver_of_our_own_send_is_observed_after_a_write_back(execenv, writer):
    # when
    sqls = await receiver_after_a_write_back(writer)
    # then: the registration was put back before the send copied the Context
    assert sqls == ["SELECT 'receiver'"]


async def test_a_block_entered_with_context_run_stays_in_that_context(execenv):
    # when
    there, in_the_task, kept = await in_another_context_of_the_task()
    # then
    assert (there, in_the_task, kept) == (1, 0, 0)


async def test_an_empty_context_entered_inside_a_block_stays_empty(execenv):
    # when
    active = await empty_context_inside_a_block()
    # then
    assert active == 0


@WRITER
async def test_a_dropped_registration_is_put_back_in_its_own_context_only(execenv, writer):
    # when
    in_an_empty_context, in_the_task = await empty_context_after_a_write_back(writer)
    # then
    assert (in_an_empty_context, in_the_task) == (0, 1)


async def test_another_context_s_registration_under_a_reused_id_is_ignored(execenv):
    # when
    active = await registration_under_a_reused_id()
    # then
    assert active == 0


def test_a_block_outside_a_task_is_kept_by_its_context_only():
    # when
    inside, after = observed_without_a_loop()
    # then
    assert (inside, after) == (1, 0)

"""A block left in a task that did not open it, or with no record at all (ADR-0011 Decision 5,
amended 2026-11-30): only an instance entered once may be left from another task; a shared one
refuses and touches no record; done tasks' records go."""

import pytest

from asyncopation import ConcurrentQueryError
from asyncopation.transaction.core import MARKED_EXIT_MESSAGE
from tests.support.transaction.unit_records import (
    exit_without_a_record,
    generator_finalized_after_its_task_was_collected,
    once_entered_instance_exited_after_its_owner_ended,
    shared_block_abandoned_with_a_rollback_exc,
    shared_generator_finalized_during_another_block,
    shared_instance_exited_from_another_task_with_one_record,
    shared_record_of_a_done_owner,
)


@pytest.mark.parametrize("how", ["anext", "break"])
async def test_a_shared_generator_finalized_elsewhere_leaves_another_tasks_block_alone(
    execenv, how
):
    # when: a generator on the shared instance is finalized while another task runs a block on it
    finalized = await shared_generator_finalized_during_another_block(execenv, how)
    # then: the other task's block commits both of its writes
    assert finalized.victim_error is None
    assert finalized.victim_logged == [
        ("execute", "INSERT victim-1"),
        ("execute", "INSERT victim-2"),
        ("commit", None),
    ]


@pytest.mark.parametrize("how", ["anext", "break"])
async def test_a_shared_generator_finalized_elsewhere_returns_its_pin_once_its_task_is_gone(
    execenv, how
):
    # when
    finalized = await shared_generator_finalized_during_another_block(execenv, how)
    # then
    assert finalized.in_flight == 0


async def test_a_shared_instance_refuses_an_exit_from_another_task_even_with_one_record(execenv):
    # when: entered twice (one block already left), its one open record is exited from a child
    refused = await shared_instance_exited_from_another_task_with_one_record(execenv)
    # then: refused, and the owner's block is untouched (it commits afterwards)
    assert type(refused.error) is RuntimeError
    assert "contextlib.aclosing" in str(refused.error)
    assert refused.owner_kinds == ["begin", "commit", "begin", "commit"]
    assert refused.in_flight == 0


async def test_an_instance_entered_once_left_after_its_owner_ended_reaches_the_owner_check_and_returns_its_pin(
    execenv,
):
    # when
    left = await once_entered_instance_exited_after_its_owner_ended(execenv)
    # then: the record was used (its COMMIT reached the owner check) and the pin was returned
    assert type(left.error) is ConcurrentQueryError
    assert left.in_flight == 0


async def test_an_exit_without_any_record_and_with_an_exception_does_nothing():
    # when
    returned, raised = await exit_without_a_record(with_exception=True)
    # then: the block's exception propagates unchanged
    assert (returned, raised) == (None, None)


async def test_an_exit_without_any_record_and_without_an_exception_raises_runtime_error():
    # when
    _returned, raised = await exit_without_a_record(with_exception=False)
    # then
    assert type(raised) is RuntimeError
    assert "no open block" in str(raised)
    assert str(raised) != MARKED_EXIT_MESSAGE


async def test_a_generator_finalized_after_its_task_was_collected_reports_no_error(execenv):
    # when
    collected = await generator_finalized_after_its_task_was_collected(execenv)
    # then
    assert collected.finalizer_errors == []


async def test_a_generator_finalized_after_its_task_was_collected_returns_its_pin(execenv):
    # when
    collected = await generator_finalized_after_its_task_was_collected(execenv)
    # then: no COMMIT; the driver's reset ended the transaction on return
    assert collected.kinds == ["begin", "rollback"]
    assert (collected.in_flight, collected.released) == (0, [True])


@pytest.mark.parametrize("kind", ["timeout", "value"])
async def test_a_shared_block_abandoned_with_a_rollback_exc_returns_its_pin(execenv, kind):
    # when: rollback_exc's traceback holds the owner task (through asyncio.timeout for "timeout")
    collected = await shared_block_abandoned_with_a_rollback_exc(execenv, kind)
    # then
    assert collected.in_flight == 0


async def test_a_done_owner_task_drops_its_records_of_a_shared_instance(execenv):
    # when: the owner left a block open and finished; it stays referenced, nothing else runs
    done = await shared_record_of_a_done_owner(execenv)
    # then: the done callback alone dropped the record
    assert (done.records_while_running, done.owner_done) == (1, True)
    assert done.records_once_done == 0


async def test_the_open_pin_of_a_done_owner_is_returned_once_the_owner_is_dropped(execenv):
    # when
    done = await shared_record_of_a_done_owner(execenv)
    # then
    assert done.in_flight == 0

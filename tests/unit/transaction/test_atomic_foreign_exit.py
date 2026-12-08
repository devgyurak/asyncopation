"""A block left in a task that did not open it, or with no record at all (ADR-0011 Decision 5,
amended 2026-11-30): only an instance entered once may be left from another task; a shared one
refuses and touches no record; done tasks' records go."""

import pytest
from django.db.transaction import TransactionManagementError

from asyncopation import ConcurrentQueryError
from asyncopation.transaction.core import MARKED_EXIT_MESSAGE
from tests.support.transaction.unit_atomic import (
    blocks_left_after_the_pin_closed,
    kept_state_after_a_raw_pin_exit,
    nested_block_left_after_the_outer_one_and_the_raw_pin,
    statement_after_a_refused_exit_inside_a_pin,
)
from tests.support.transaction.unit_closers import (
    fresh_generator_closed_inside_another_instances_block,
    refused_close_kept_after_the_closing_task_ended,
    shared_generator_closed_by_a_generator_of_another_task,
    shared_generator_closed_in_a_block_after_its_owner_ended,
)
from tests.support.transaction.unit_records import (
    exit_beside_a_done_tasks_record_of_the_same_frame,
    exit_without_a_record,
    generator_finalized_after_its_task_was_collected,
    once_entered_instance_exited_after_its_owner_ended,
    shared_block_abandoned_with_a_rollback_exc,
    shared_generator_closed_by_a_task_without_a_block,
    shared_generator_closed_inside_another_tasks_block,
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


@pytest.mark.parametrize("kind", ["timeout", "value"])
async def test_closing_a_shared_block_abandoned_with_a_rollback_exc_elsewhere_is_refused(
    execenv, kind
):
    # when: the generator is closed in a task that holds no record of the shared instance
    collected = await shared_block_abandoned_with_a_rollback_exc(execenv, kind)
    # then
    assert type(collected.close_error) is RuntimeError
    assert "contextlib.aclosing" in str(collected.close_error)
    assert collected.finalizer_errors == []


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


# -- a shared generator closed inside another task's block on the same instance ---------------
# "exit_stack" / "helper": A's generator enters S through AsyncExitStack.enter_async_context or a
# helper coroutine, so its exit (running in B) matches no record by frame.
GENERATOR_ENTRY = pytest.mark.parametrize("generator_entry", ["direct", "exit_stack", "helper"])


@GENERATOR_ENTRY
async def test_closing_a_shared_generator_inside_another_tasks_block_raises_runtime_error(
    execenv, generator_entry
):
    # when: task B, inside its own `async with S:`, closes task A's generator that holds S
    closed = await shared_generator_closed_inside_another_tasks_block(execenv, generator_entry)
    # then: the shared-instance refusal, naming contextlib.aclosing
    assert type(closed.close_error) is RuntimeError
    assert "contextlib.aclosing" in str(closed.close_error)


@GENERATOR_ENTRY
async def test_a_refused_close_inside_another_tasks_block_leaves_that_block_intact(
    execenv, generator_entry
):
    # when
    closed = await shared_generator_closed_inside_another_tasks_block(execenv, generator_entry)
    # then: B's next statement runs on B's own pin (no third borrow), and B's block exits cleanly
    assert closed.statement_error is None
    assert closed.same_executor is True
    assert closed.borrows == 2
    assert closed.block_error is None


@GENERATOR_ENTRY
async def test_the_block_of_a_task_that_refused_a_close_commits_its_own_writes(
    execenv, generator_entry
):
    # when
    closed = await shared_generator_closed_inside_another_tasks_block(execenv, generator_entry)
    # then: A's BEGIN and write; B's BEGIN, both writes and COMMIT; A's block is not left
    assert closed.logged == [
        ("begin", None),
        ("execute", "INSERT gen"),
        ("begin", None),
        ("execute", "INSERT b1"),
        ("execute", "INSERT b2"),
        ("commit", None),
    ]


@GENERATOR_ENTRY
async def test_the_owner_pin_of_a_generator_refused_elsewhere_is_returned_once_the_owner_is_done(
    execenv, generator_entry
):
    # when
    closed = await shared_generator_closed_inside_another_tasks_block(execenv, generator_entry)
    # then: held while A lives; returned (the driver's reset rolls back) once A is done and dropped
    assert closed.in_flight_while_owner_alive == 1
    assert closed.settled is True
    assert closed.logged_after[-1] == ("rollback", None)
    assert closed.released == [True, True]


# -- a shared generator closed in a block after its owner task ended -------------------------
async def test_closing_a_shared_generator_whose_owner_ended_inside_a_block_raises_runtime_error(
    execenv,
):
    # when: A's generator holds S, A ends (its record dropped); task B closes it inside `async with S:`
    closed = await shared_generator_closed_in_a_block_after_its_owner_ended(execenv)
    # then: the generator's exit does not fall back to B's record; the shared-instance refusal
    assert closed.owner_settled is True
    assert type(closed.close_error) is RuntimeError
    assert "contextlib.aclosing" in str(closed.close_error)


async def test_the_block_closing_a_generator_whose_owner_ended_commits_both_its_writes(execenv):
    # when
    closed = await shared_generator_closed_in_a_block_after_its_owner_ended(execenv)
    # then: A's BEGIN, write and reset; B's writes both on B's pin, in B's transaction, committed
    assert closed.statement_error is None
    assert closed.same_executor is True
    assert closed.block_error is None
    assert closed.logged == [
        ("begin", None),
        ("execute", "INSERT gen"),
        ("rollback", None),
        ("begin", None),
        ("execute", "INSERT b1"),
        ("execute", "INSERT b2"),
        ("commit", None),
    ]
    assert closed.in_flight == 0


# -- a done task's record never counts as entered elsewhere (white box) ----------------------
async def test_a_done_tasks_record_of_the_exiting_frame_does_not_stop_the_fallback_to_the_last_record(
    execenv,
):
    # when: a still-referenced done task holds a record entered by the frame leaving the block
    left = await exit_beside_a_done_tasks_record_of_the_same_frame(execenv)
    # then: the exit left the current task's own block (committed) and not the done task's record
    assert left.error is None
    assert left.logged == [
        ("begin", None),
        ("commit", None),
        ("begin", None),
        ("execute", "INSERT inner"),
        ("commit", None),
    ]
    assert left.planted_kept is True
    assert left.in_flight == 0


# -- a refused close inside a generator's own block of the same shared instance ---------------
async def test_a_generator_closing_another_tasks_shared_generator_inside_its_block_is_refused(
    execenv,
):
    # when: the generator task B iterates opens a block on S and closes A's generator holding S
    closed = await shared_generator_closed_by_a_generator_of_another_task(execenv)
    # then
    assert type(closed.close_error) is RuntimeError
    assert "contextlib.aclosing" in str(closed.close_error)


async def test_a_refused_close_leaves_the_closing_generators_own_pin_usable(execenv):
    # when
    closed = await shared_generator_closed_by_a_generator_of_another_task(execenv)
    # then: the refusal ended only A's generator's pin; B's generator writes on its own pin
    assert closed.statement_error is None
    assert closed.same_executor is True
    assert closed.block_error is None


async def test_the_block_of_a_generator_that_refused_a_close_commits_its_own_writes(execenv):
    # when
    closed = await shared_generator_closed_by_a_generator_of_another_task(execenv)
    # then: A's BEGIN and write; B's BEGIN, both writes and COMMIT; A's block is not left
    assert closed.logged == [
        ("begin", None),
        ("execute", "INSERT gen"),
        ("begin", None),
        ("execute", "INSERT b1"),
        ("execute", "INSERT b2"),
        ("commit", None),
    ]


async def test_the_owner_pin_refused_by_a_closing_generator_is_returned_once_the_owner_is_done(
    execenv,
):
    # when
    closed = await shared_generator_closed_by_a_generator_of_another_task(execenv)
    # then: held while A lives; returned (the driver's reset rolls back) once A is dropped
    assert closed.in_flight_while_owner_alive == 1
    assert closed.settled is True
    assert closed.logged_after[-1] == ("rollback", None)


# -- a fresh instance's generator closed inside a block of another instance -------------------
async def test_closing_a_fresh_instances_generator_inside_another_instances_block_completes(
    execenv,
):
    # when: task B, inside its own block on X, closes A's generator holding a fresh instance Y
    closed = await fresh_generator_closed_inside_another_instances_block(execenv)
    # then: Y was entered once, so its only record is left from B
    assert closed.close_error is None
    assert closed.block_error is None


async def test_a_block_closing_a_fresh_instances_generator_keeps_writing_in_its_own_transaction(
    execenv,
):
    # when
    closed = await fresh_generator_closed_inside_another_instances_block(execenv)
    # then: Y's block rolled back; B's second write stays on B's pin and B commits both writes
    assert closed.statement_error is None
    assert closed.same_executor is True
    assert closed.logged == [
        ("begin", None),
        ("execute", "INSERT gen"),
        ("begin", None),
        ("execute", "INSERT b1"),
        ("rollback", None),
        ("execute", "INSERT b2"),
        ("commit", None),
    ]


async def test_the_pin_of_a_fresh_instances_generator_closed_elsewhere_is_returned_at_once(
    execenv,
):
    # when
    closed = await fresh_generator_closed_inside_another_instances_block(execenv)
    # then: returned by the close, while A is still alive
    assert closed.in_flight_while_owner_alive == 0
    assert closed.settled is True


# -- the error of a refused close kept beyond the closing task --------------------------------
@pytest.mark.parametrize(("how", "left"), [("exited", True), ("abandoned", False)])
async def test_a_kept_refusal_does_not_keep_the_closing_tasks_pin(execenv, how, left):
    # when: B (its own block on S left normally, or still open at its end) keeps the RuntimeError
    kept = await refused_close_kept_after_the_closing_task_ended(execenv, how)
    # then: once both tasks are gone every pin is returned, the error still referenced
    assert type(kept.error) is RuntimeError
    assert kept.block_left is left
    assert kept.settled is True
    assert kept.in_flight == 0


@GENERATOR_ENTRY
async def test_a_task_without_a_block_closing_a_shared_generator_is_refused(
    execenv, generator_entry
):
    # when
    closed = await shared_generator_closed_by_a_task_without_a_block(execenv, generator_entry)
    # then
    assert type(closed.close_error) is RuntimeError
    assert "contextlib.aclosing" in str(closed.close_error)


@GENERATOR_ENTRY
async def test_the_owners_pin_held_by_the_closed_generator_refuses_for_good(
    execenv, generator_entry
):
    # when: the generator entered directly, through an AsyncExitStack or a helper
    closed = await shared_generator_closed_by_a_task_without_a_block(execenv, generator_entry)
    # then
    assert closed.holder_gone is True
    assert type(closed.use_error) is ConcurrentQueryError
    assert closed.settled is True


async def test_a_refused_exit_inside_a_pin_refuses_the_owner_s_next_statement(execenv):
    # when
    refused = await statement_after_a_refused_exit_inside_a_pin(execenv)
    # then: the state stays marked while the pin is open, so the gate refuses
    assert type(refused.exit_error) is ConcurrentQueryError
    assert type(refused.statement_error) is TransactionManagementError


async def test_the_owner_s_refused_statement_is_raised_from_the_refused_exit(execenv):
    # when
    refused = await statement_after_a_refused_exit_inside_a_pin(execenv)
    # then
    assert refused.statement_error is not None
    assert refused.statement_error.__cause__ is refused.exit_error


@pytest.mark.parametrize("pin_exit_fails", [False, True], ids=["normal", "pin-exit-raises"])
async def test_the_pin_exit_clears_a_state_a_refused_exit_left_in_the_slot(execenv, pin_exit_fails):
    # when
    kept = await kept_state_after_a_raw_pin_exit(execenv, pin_exit_fails=pin_exit_fails)
    # then
    assert kept.kept_before is True
    assert kept.slot_after is None


@pytest.mark.parametrize("pin_exit_fails", [False, True], ids=["normal", "pin-exit-raises"])
async def test_the_pin_exit_drops_the_error_of_a_state_left_in_the_slot(execenv, pin_exit_fails):
    # when
    kept = await kept_state_after_a_raw_pin_exit(execenv, pin_exit_fails=pin_exit_fails)
    # then
    assert kept.rollback_exc_after is None


@pytest.mark.parametrize("pin_exit_fails", [False, True], ids=["normal", "pin-exit-raises"])
async def test_the_pin_exit_keeps_the_mark_of_a_state_left_in_the_slot(execenv, pin_exit_fails):
    # when
    kept = await kept_state_after_a_raw_pin_exit(execenv, pin_exit_fails=pin_exit_fails)
    # then: only the error is forgotten (forget_rollback_exc)
    assert kept.needs_rollback_after is True


async def test_a_raw_pin_exit_whose_stream_close_fails_still_raises_that_failure(execenv):
    # when
    kept = await kept_state_after_a_raw_pin_exit(execenv, pin_exit_fails=True)
    # then: the scenario's pin exit raised, so the slot was cleared on that path too
    assert str(kept.pin_error) == "the close failed"


async def test_a_nested_block_without_savepoint_left_after_its_outer_block_and_the_raw_pin_raises_the_marked_exit_error(
    execenv,
):
    # when
    left = await nested_block_left_after_the_outer_one_and_the_raw_pin(savepoint=False)
    # then: the outer exit left the dropped state marked, without its error (ADR-0001 10b)
    assert type(left.outer_error) is ConcurrentQueryError
    assert type(left.nested_error) is TransactionManagementError
    assert str(left.nested_error) == MARKED_EXIT_MESSAGE
    assert left.nested_error.__cause__ is None
    assert left.after_outer == (True, None)


async def test_a_nested_block_with_a_savepoint_left_after_its_outer_block_and_the_raw_pin_is_refused(
    execenv,
):
    # when
    left = await nested_block_left_after_the_outer_one_and_the_raw_pin(savepoint=True)
    # then: its RELEASE SAVEPOINT is a request on the closed pin, and that error is not kept on
    # the state
    assert type(left.outer_error) is ConcurrentQueryError
    assert type(left.nested_error) is ConcurrentQueryError
    assert left.after_nested == (True, None)


# blocks A > B > C (nested; "-" without a savepoint, "s" with one) left after the pin closed
CAUSED = [
    pytest.param("raw-pin", "CBA", id="in-nesting-order-after-the-raw-pin"),
    pytest.param("raw-pin", "ACB", id="outermost-first-after-the-raw-pin"),
    pytest.param("refused-outer-exit", "CBA", id="after-a-refused-outermost-exit"),
]


@pytest.mark.parametrize(("empties", "order"), CAUSED)
async def test_a_body_error_left_after_the_pin_closed_stays_the_marked_exit_cause(
    execenv, empties, order
):
    # when: C, without a savepoint, is left with a body error, then B, also without one
    errors = await blocks_left_after_the_pin_closed(
        empties=empties, savepoints="--", order=order, body="C"
    )
    # then: the state keeps C's own exception (ADR-0011 Decision 7)
    assert type(errors["C"]) is ValueError
    assert type(errors["B"]) is TransactionManagementError
    assert errors["B"].__cause__ is errors["C"]


@pytest.mark.parametrize("empties", ["raw-pin", "refused-outer-exit"])
async def test_only_the_first_enclosing_block_left_raises_from_the_kept_body_error(
    execenv, empties
):
    # when: D is left with a body error, then C and B (none has a savepoint)
    errors = await blocks_left_after_the_pin_closed(
        empties=empties, savepoints="---", order="DCBA", body="D"
    )
    # then: C raises from D's exception, and its exit drops it, so B's error has no cause
    assert type(errors["C"]) is TransactionManagementError
    assert errors["C"].__cause__ is errors["D"]
    assert type(errors["B"]) is TransactionManagementError
    assert errors["B"].__cause__ is None


async def test_a_body_error_that_left_the_enclosing_block_too_is_the_next_block_s_cause(execenv):
    # when: D is left with a body error, C with that error propagating out of it, then B
    errors = await blocks_left_after_the_pin_closed(
        empties="raw-pin", savepoints="---", order="DCBA", body="DC"
    )
    # then: C keeps it on the state (its own body's exception), so B raises from it
    assert errors["C"] is errors["D"]
    assert type(errors["B"]) is TransactionManagementError
    assert errors["B"].__cause__ is errors["D"]


async def test_a_refused_rollback_to_savepoint_between_drops_the_kept_body_error(execenv):
    # when: D, without a savepoint, is left with a body error, C, with one, normally, then B
    errors = await blocks_left_after_the_pin_closed(
        empties="raw-pin", savepoints="-s-", order="DCBA", body="D"
    )
    # then: C's ROLLBACK TO SAVEPOINT on the closed pin is refused, and its exit drops what the
    # state held, so B's error has no cause
    assert type(errors["C"]) is ConcurrentQueryError
    assert type(errors["B"]) is TransactionManagementError
    assert errors["B"].__cause__ is None


async def test_a_refused_rollback_to_savepoint_after_the_raw_pin_leaves_no_cause(execenv):
    # when: C, with a savepoint, is left with a body error, then B, without one
    errors = await blocks_left_after_the_pin_closed(
        empties="raw-pin", savepoints="-s", order="CBA", body="C"
    )
    # then: the closed pin's error C's exit marked the state with is dropped (ADR-0011 Decision 7)
    assert type(errors["B"]) is TransactionManagementError
    assert errors["B"].__cause__ is None


# (savepoints, order, body) with B left while C is open, before C
MISORDERED = [
    pytest.param("--", "BCA", "", id="middle-block-left-out-of-nesting-order"),
    pytest.param("--", "BCA", "B", id="middle-block-left-out-of-nesting-order-with-a-body-error"),
    pytest.param("ss", "ABC", "", id="outermost-then-middle-left-out-of-nesting-order"),
]


@pytest.mark.parametrize(("savepoints", "order", "body"), MISORDERED)
async def test_a_block_left_out_of_nesting_order_after_the_raw_pin_leaves_the_next_no_cause(
    execenv, savepoints, order, body
):
    # when
    errors = await blocks_left_after_the_pin_closed(
        empties="raw-pin", savepoints=savepoints, order=order, body=body
    )
    # then: B's exit drops its `RuntimeError` (Decision 6) and keeps no body exception on the
    # state, so C's marked-exit error has no cause (ADR-0011 Decision 7)
    assert type(errors["C"]) is TransactionManagementError
    assert errors["C"].__cause__ is None


async def test_a_refused_rollback_to_savepoint_after_the_raw_pin_is_a_note_on_the_body_error(
    execenv,
):
    # when: C, with a savepoint, is left with a body error
    errors = await blocks_left_after_the_pin_closed(
        empties="raw-pin", savepoints="-s", order="CBA", body="C"
    )
    # then: its ROLLBACK TO SAVEPOINT on the closed pin is refused, a note on the body's exception
    assert type(errors["C"]) is ValueError
    assert "ConcurrentQueryError" in errors["C"].__notes__[0]


@pytest.mark.parametrize(
    ("savepoints", "order"),
    [
        pytest.param("--", "BCA", id="middle-block-left-out-of-nesting-order"),
        pytest.param("ss", "ABC", id="outermost-then-middle-left-out-of-nesting-order"),
    ],
)
async def test_a_block_left_out_of_nesting_order_after_the_raw_pin_raises_runtime_error(
    execenv, savepoints, order
):
    # when
    errors = await blocks_left_after_the_pin_closed(
        empties="raw-pin", savepoints=savepoints, order=order
    )
    # then: B is left while C is open (ADR-0011 Decision 6)
    assert type(errors["B"]) is RuntimeError

"""Blocks of one transaction exit in the reverse order of entry (ADR-0011 Decision 6, amended
2026-11-30): a block left while a generator's block inside it is still open does not commit."""

import pytest
from django.db.transaction import TransactionManagementError

from asyncopation.transaction.core import MARKED_EXIT_MESSAGE, MISORDERED_EXIT_MESSAGE
from tests.support.transaction.unit_atomic import notes_of
from tests.support.transaction.unit_closers import generator_closed_inside_a_later_block_of_its_task
from tests.support.transaction.unit_records import (
    nested_block_exited_before_its_inner_one,
    outer_block_around_a_broken_async_for,
    outer_block_left_while_the_generator_is_still_open,
    shared_instance_around_its_own_generator,
)

AROUND = pytest.mark.parametrize("how", ["aclose", "gc"])


async def test_an_outer_block_around_a_broken_async_for_raises_instead_of_committing(execenv):
    # when
    out_of_order = await outer_block_around_a_broken_async_for(execenv, raises=False)
    # then
    assert type(out_of_order.error) is RuntimeError
    assert str(out_of_order.error) == MISORDERED_EXIT_MESSAGE
    assert out_of_order.kinds == ["begin", "execute", "savepoint", "rollback"]
    assert out_of_order.hooks == []


async def test_an_outer_block_around_a_broken_async_for_returns_its_pin(execenv):
    # when
    out_of_order = await outer_block_around_a_broken_async_for(execenv, raises=False)
    # then
    assert (out_of_order.in_flight, out_of_order.released) == (0, [True])


async def test_the_generator_closed_later_leaves_its_block_without_any_request(execenv):
    # when
    out_of_order = await outer_block_around_a_broken_async_for(execenv, raises=False)
    # then: aclose() completes (its GeneratorExit carries the error as a note)
    assert out_of_order.close_error is None
    assert out_of_order.kinds_after_close == out_of_order.kinds


async def test_an_outer_block_that_raised_keeps_its_exception_with_the_order_error_as_a_note(
    execenv,
):
    # when
    out_of_order = await outer_block_around_a_broken_async_for(execenv, raises=True)
    # then
    assert type(out_of_order.error) is ValueError
    assert len(notes_of(out_of_order.error)) == 1
    assert "contextlib.aclosing" in notes_of(out_of_order.error)[0]
    assert out_of_order.kinds == ["begin", "execute", "savepoint", "rollback"]


async def test_a_nested_block_left_before_its_inner_one_raises_and_marks_the_transaction(execenv):
    # when
    nested = await nested_block_exited_before_its_inner_one(execenv)
    # then: the middle block raised; the outer block's next statement is refused because of it
    assert type(nested.middle_error) is RuntimeError
    assert type(nested.after) is TransactionManagementError
    assert nested.after.__cause__ is nested.middle_error


async def test_the_outer_block_of_a_misordered_nested_exit_rolls_back(execenv):
    # when
    nested = await nested_block_exited_before_its_inner_one(execenv)
    # then: no RELEASE / ROLLBACK TO for the misordered block or the generator's (sids nulled)
    assert nested.kinds == ["begin", "savepoint", "savepoint", "rollback"]
    assert type(nested.outer_error) is TransactionManagementError
    assert str(nested.outer_error) == MARKED_EXIT_MESSAGE
    assert nested.in_flight == 0


async def test_the_generator_of_a_misordered_nested_exit_closes_inside_the_outer_block(execenv):
    # when
    nested = await nested_block_exited_before_its_inner_one(execenv)
    # then: aclose() completes (its block sends nothing: the transaction is already marked)
    assert nested.close_error is None
    assert nested.kinds_after_close == ["begin", "savepoint", "savepoint"]


async def test_an_outer_block_left_with_the_generator_still_open_raises_the_order_error(execenv):
    # when: the middle block's order error was caught inside the outer block
    left = await outer_block_left_while_the_generator_is_still_open(execenv)
    # then
    assert type(left.middle_error) is RuntimeError
    assert type(left.outer_error) is RuntimeError
    assert str(left.outer_error) == MISORDERED_EXIT_MESSAGE


async def test_an_outer_block_left_with_the_generator_still_open_rolls_back_once(execenv):
    # when
    left = await outer_block_left_while_the_generator_is_still_open(execenv)
    # then: one ROLLBACK, no RELEASE / ROLLBACK TO for the middle block or the generator's
    assert left.kinds == ["begin", "savepoint", "savepoint", "rollback"]


async def test_an_outer_block_left_with_the_generator_still_open_returns_its_pin(execenv):
    # when
    left = await outer_block_left_while_the_generator_is_still_open(execenv)
    # then
    assert (left.in_flight, left.released) == (0, [True])


async def test_the_generator_closed_after_the_outer_block_sends_no_request(execenv):
    # when
    left = await outer_block_left_while_the_generator_is_still_open(execenv)
    # then: aclose() completes (its GeneratorExit carries the order error as a note)
    assert left.close_error is None
    assert left.kinds_after_close == left.kinds


# -- one shared instance around a generator that enters it too (same task) ---------------------
@AROUND
async def test_a_shared_block_around_its_own_broken_off_generator_raises_the_order_error(
    execenv, how
):
    # when: the generator is closed later in this task ("aclose") or dropped and finalized ("gc")
    around = await shared_instance_around_its_own_generator(execenv, how)
    # then: the outer exit left the outer record, not the generator's
    assert type(around.error) is RuntimeError
    assert str(around.error) == MISORDERED_EXIT_MESSAGE


@AROUND
async def test_a_shared_block_around_its_own_broken_off_generator_rolls_back(execenv, how):
    # when
    around = await shared_instance_around_its_own_generator(execenv, how)
    # then: no RELEASE / COMMIT; one ROLLBACK
    assert around.kinds == ["begin", "execute", "savepoint", "rollback"]


@AROUND
async def test_a_shared_block_around_its_own_broken_off_generator_returns_its_pin(execenv, how):
    # when
    around = await shared_instance_around_its_own_generator(execenv, how)
    # then
    assert (around.in_flight, around.released) == (0, [True])


async def test_the_generator_of_a_shared_block_closed_afterwards_sends_no_request(execenv):
    # when: the generator is kept and closed in this task after the outer block
    around = await shared_instance_around_its_own_generator(execenv, "aclose")
    # then: aclose() completes; no loop finalizer ran
    assert around.close_error is None
    assert around.finalizer_errors == []
    assert around.kinds_after_close == around.kinds
    assert around.in_flight_after_close == 0


async def test_the_loop_finalizer_of_a_dropped_generator_of_a_shared_block_is_refused(execenv):
    # when: the generator is dropped at the break; the loop finalizes it in a task of its own
    around = await shared_instance_around_its_own_generator(execenv, "gc")
    # then: that exit is in a task without a record of the shared instance: refused
    assert around.finalized is True
    assert len(around.finalizer_errors) == 1
    assert type(around.finalizer_errors[0]) is RuntimeError
    assert "contextlib.aclosing" in str(around.finalizer_errors[0])


async def test_a_dropped_generator_of_a_shared_block_sends_no_request_once_finalized(execenv):
    # when
    around = await shared_instance_around_its_own_generator(execenv, "gc")
    # then: nothing after the outer block's ROLLBACK, and the pin is returned
    assert around.kinds_after_close == around.kinds
    assert around.in_flight_after_close == 0


# -- a generator closed inside a later block of its own task ----------------------------------
async def test_a_generator_closed_inside_a_later_block_leaves_its_own_record(execenv):
    # when: outer S { gen holds S; second S { gen.aclose() } } in one task
    later = await generator_closed_inside_a_later_block_of_its_task(execenv)
    # then: no ROLLBACK TO / RELEASE of the second block's savepoint; nothing sent by the close
    assert later.close_error is None
    assert later.logged_after_close == [
        ("begin", None),
        ("execute", "INSERT outer"),
        ("savepoint", "s_x1"),
        ("execute", "INSERT gen"),
        ("savepoint", "s_x2"),
        ("execute", "INSERT inner"),
    ]


async def test_a_generator_closed_inside_a_later_block_reports_the_misordered_exit(execenv):
    # when
    later = await generator_closed_inside_a_later_block_of_its_task(execenv)
    # then: its block encloses the still-open second block: the order error, as a note
    assert len(later.close_notes) == 1
    assert MISORDERED_EXIT_MESSAGE in later.close_notes[0]


async def test_the_blocks_around_a_generator_closed_in_a_later_block_cannot_commit(execenv):
    # when
    later = await generator_closed_inside_a_later_block_of_its_task(execenv)
    # then: the transaction is marked; later writes are refused and both blocks end with D3
    assert type(later.inner_statement) is TransactionManagementError
    assert type(later.inner_error) is TransactionManagementError
    assert str(later.inner_error) == MARKED_EXIT_MESSAGE
    assert type(later.outer_statement) is TransactionManagementError
    assert type(later.error) is TransactionManagementError
    assert str(later.error) == MARKED_EXIT_MESSAGE


async def test_the_transaction_of_a_generator_closed_in_a_later_block_rolls_back_once(execenv):
    # when
    later = await generator_closed_inside_a_later_block_of_its_task(execenv)
    # then: one ROLLBACK, no COMMIT, the pin returned
    assert later.logged == [*later.logged_after_close, ("rollback", None)]
    assert later.in_flight == 0

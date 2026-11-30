"""Blocks of one transaction exit in the reverse order of entry (ADR-0011 Decision 6, amended
2026-11-30): a block left while a generator's block inside it is still open does not commit."""

from django.db.transaction import TransactionManagementError

from asyncopation.transaction.core import MARKED_EXIT_MESSAGE, MISORDERED_EXIT_MESSAGE
from tests.support.transaction.unit_atomic import notes_of
from tests.support.transaction.unit_records import (
    nested_block_exited_before_its_inner_one,
    outer_block_around_a_broken_async_for,
)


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

"""`async_atomic` blocks over the recording driver: the control sequence each shape sends, the alias,
the transaction slot of the pinned executor and the durable check (ADR-0011 Decisions 1, 4-6)."""

import pytest
from django.core.exceptions import ImproperlyConfigured

from asyncopation.connection.executor import current_executor
from asyncopation.transaction import async_atomic
from asyncopation.transaction.atomic import AsyncAtomic
from asyncopation.transaction.core import DURABLE_MESSAGE
from tests.support.transaction.unit_atomic import (
    block_inside_a_raw_pin,
    caught_nested_failure,
    durable_inside_a_block,
    enter_and_exit,
    kinds,
    logged,
    nested_twice_in_one_block,
    transaction_slot,
)
from tests.support.transaction.unit_hooks import ensure_driver_message
from tests.support.transaction.unit_script import raised_by


def test_async_atomic_returns_an_async_atomic():
    # when
    block = async_atomic()
    # then
    assert isinstance(block, AsyncAtomic)


async def test_an_empty_block_begins_and_commits(execenv):
    # when
    await enter_and_exit(async_atomic())
    # then
    assert logged(execenv) == [("begin", None), ("commit", None)]


async def test_a_nested_block_creates_and_releases_a_savepoint(execenv):
    # when
    async with async_atomic():
        await enter_and_exit(async_atomic())
    # then
    assert logged(execenv) == [
        ("begin", None),
        ("savepoint", "s_x1"),
        ("release_savepoint", "s_x1"),
        ("commit", None),
    ]


async def test_two_nested_blocks_of_one_transaction_use_numbered_savepoints(execenv):
    # when
    await nested_twice_in_one_block()
    # then
    assert logged(execenv) == [
        ("begin", None),
        ("savepoint", "s_x1"),
        ("release_savepoint", "s_x1"),
        ("savepoint", "s_x2"),
        ("release_savepoint", "s_x2"),
        ("commit", None),
    ]


async def test_a_nested_block_without_savepoint_sends_nothing(execenv):
    # when
    async with async_atomic():
        await enter_and_exit(async_atomic(savepoint=False))
    # then
    assert kinds(execenv) == ["begin", "commit"]


async def test_a_durable_outermost_block_begins_and_commits(execenv):
    # when
    await enter_and_exit(async_atomic(durable=True))
    # then
    assert kinds(execenv) == ["begin", "commit"]


async def test_a_block_that_raises_rolls_back_and_propagates_the_exception(execenv):
    # when / then
    with pytest.raises(ValueError, match="block failed"):
        async with async_atomic():
            raise ValueError("block failed")
    assert kinds(execenv) == ["begin", "rollback"]


async def test_a_caught_nested_failure_rolls_back_to_its_savepoint_and_the_outer_block_commits(
    execenv,
):
    # when
    await caught_nested_failure()
    # then
    assert logged(execenv) == [
        ("begin", None),
        ("savepoint", "s_x1"),
        ("rollback_to_savepoint", "s_x1"),
        ("release_savepoint", "s_x1"),
        ("commit", None),
    ]


async def test_using_none_is_the_default_alias(execenv):
    # when
    await enter_and_exit(async_atomic(using=None))
    # then
    assert (kinds(execenv, "default"), kinds(execenv, "other")) == (["begin", "commit"], [])


async def test_using_names_the_alias_of_the_block(execenv):
    # when
    await enter_and_exit(async_atomic(using="other"))
    # then
    assert (kinds(execenv, "default"), kinds(execenv, "other")) == ([], ["begin", "commit"])


async def test_a_block_of_another_alias_nests_independently(execenv):
    # when
    async with async_atomic():
        await enter_and_exit(async_atomic(using="other"))
    # then
    assert (kinds(execenv, "default"), kinds(execenv, "other")) == (
        ["begin", "commit"],
        ["begin", "commit"],
    )


async def test_a_block_inside_a_raw_pin_is_the_outermost_block(execenv):
    # when
    await block_inside_a_raw_pin()
    # then
    assert kinds(execenv) == ["begin", "commit"]


async def test_a_block_of_an_unknown_alias_raises_improperly_configured(execenv):
    # given
    expected = await ensure_driver_message("missing")
    # when
    error = await raised_by(enter_and_exit(async_atomic(using="missing")))
    # then
    assert type(error) is ImproperlyConfigured
    assert str(error) == expected


async def test_the_block_runs_on_a_pinned_executor(execenv):
    # when
    async with async_atomic():
        pinned = current_executor("default").pinned
    # then
    assert pinned is True


async def test_the_outermost_block_sets_the_transaction_slot_of_the_executor(execenv):
    # when
    slot = await transaction_slot()
    # then
    assert slot.inside is not None
    assert slot.inside.needs_rollback is False


async def test_a_nested_block_shares_the_transaction_state_of_the_outermost(execenv):
    # when
    slot = await transaction_slot()
    # then
    assert slot.nested_inside is slot.inside


async def test_the_transaction_slot_is_none_after_the_block(execenv):
    # when
    slot = await transaction_slot()
    # then
    assert slot.after is None
    assert slot.pinned_after is False


async def test_a_durable_block_nested_in_another_raises_djangos_runtime_error(execenv):
    # when
    durable = await durable_inside_a_block(execenv)
    # then
    assert type(durable.error) is RuntimeError
    assert str(durable.error) == DURABLE_MESSAGE


async def test_a_refused_durable_block_restores_the_pin_depth_and_sends_nothing(execenv):
    # when
    durable = await durable_inside_a_block(execenv)
    # then
    assert (durable.depth, durable.kinds) == (1, ["begin"])

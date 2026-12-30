"""`on_commit`: run now outside a transaction, after the outermost COMMIT returned inside one, with
Django's ordering, pruning and logging (ADR-0011 Decision 10)."""

import asyncio

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError

from asyncopation.transaction import async_atomic, on_commit
from tests.support.passwords import marked_password_error
from tests.support.transaction.unit_atomic import kinds
from tests.support.transaction.unit_entry import (
    hooks_of_a_block_on_another_alias,
    on_commit_inside_a_raw_pin,
    release_failing_and_recovered,
)
from tests.support.transaction.unit_hooks import (
    AFTER_COMMIT_MESSAGE,
    CALLABLE_MESSAGE,
    DJANGO_LOGGER,
    HOOK_KINDS,
    NOT_CALLABLE,
    RUN_NOW_MESSAGE,
    HookFailure,
    Seen,
    async_failing_hook,
    block_with_hooks,
    cancelling_hook,
    capture_django_logger,
    ensure_driver_message,
    failing_hook,
    hook_of,
    hooks_around_a_savepoint_rollback,
    hooks_of_a_released_savepoint,
    observing_hook,
    on_commit_records,
    on_commit_with_an_open_stream,
    password_failing_hook,
    registering_hook,
)
from tests.support.transaction.unit_script import raised_by

# -- outside a transaction: run now ------------------------------------------------------------


@pytest.mark.parametrize("kind", HOOK_KINDS)
async def test_on_commit_outside_a_block_runs_the_callback_at_once(execenv, kind):
    # given
    log = []
    # when
    await on_commit(hook_of(kind, log, "a"))
    # then
    assert log == ["a"]


async def test_on_commit_outside_a_block_does_not_open_the_alias(execenv):
    # given
    log = []
    # when
    await on_commit(hook_of("sync", log, "a"), using="other")
    # then
    assert (log, execenv.other.opened) == (["a"], False)


async def test_on_commit_inside_a_raw_pin_without_a_block_runs_the_callback_at_once(execenv):
    # when
    inside, after = await on_commit_inside_a_raw_pin()
    # then
    assert (inside, after) == (["now"], ["now"])


async def test_on_commit_for_another_alias_inside_a_block_runs_at_once(execenv):
    # given
    log = []
    # when
    async with async_atomic():
        await on_commit(hook_of("sync", log, "a"), using="other")
        inside = list(log)
    # then
    assert inside == ["a"]


async def test_a_failing_callback_outside_a_block_propagates(execenv):
    # when / then
    with pytest.raises(HookFailure):
        await on_commit(failing_hook)


@pytest.mark.parametrize(
    ("hook", "name"),
    [
        pytest.param(failing_hook, "failing_hook", id="sync"),
        pytest.param(async_failing_hook, "async_failing_hook", id="async"),
    ],
)
async def test_a_failing_robust_callback_outside_a_block_is_logged_like_django(
    execenv, caplog, hook, name
):
    # given
    capture_django_logger(caplog)
    # when
    await on_commit(hook, robust=True)
    # then
    assert on_commit_records(caplog) == [
        (
            DJANGO_LOGGER,
            "ERROR",
            RUN_NOW_MESSAGE,
            f"Error calling {name} in on_commit() (boom).",
            True,
        )
    ]


async def test_a_robust_callback_with_a_password_error_logs_only_its_class(execenv, caplog):
    # given
    capture_django_logger(caplog)
    error = await marked_password_error("token-secret-value")
    # when
    await on_commit(password_failing_hook(error), robust=True)
    # then
    records = on_commit_records(caplog)
    text = f"{records!r}\n{caplog.text}"
    assert "token-secret-value" not in text
    assert records == [
        (
            DJANGO_LOGGER,
            "ERROR",
            RUN_NOW_MESSAGE,
            "Error calling password_failing_hook.<locals>.hook in on_commit() "
            "(the password function failed with ValueError).",
            False,
        )
    ]


async def test_robust_never_swallows_a_cancellation_of_a_callback_run_at_once(execenv):
    # when / then
    with pytest.raises(asyncio.CancelledError):
        await on_commit(cancelling_hook, robust=True)


# -- arguments --------------------------------------------------------------------------------


@pytest.mark.parametrize("using", [None, "missing"])
async def test_on_commit_refuses_a_callback_that_is_not_callable(execenv, using):
    # when
    error = await raised_by(on_commit(NOT_CALLABLE, using=using))
    # then
    assert type(error) is TypeError
    assert str(error) == CALLABLE_MESSAGE


async def test_on_commit_with_an_unknown_alias_raises_the_error_of_ensure_driver(execenv):
    # given
    expected = await ensure_driver_message("missing")
    # when
    error = await raised_by(on_commit(hook_of("sync", [], "a"), using="missing"))
    # then
    assert type(error) is ImproperlyConfigured
    assert str(error) == expected


# -- inside a transaction: after the COMMIT --------------------------------------------------


async def test_on_commit_inside_a_block_defers_the_callback_to_the_commit(execenv):
    # given
    log = []
    # when
    async with async_atomic():
        await on_commit(hook_of("sync", log, "a"))
        inside = list(log)
    # then
    assert (inside, log) == ([], ["a"])


async def test_hooks_run_in_registration_order_after_the_commit(execenv):
    # given
    log = []
    # when
    async with async_atomic():
        await on_commit(hook_of("async", log, "a"))
        await on_commit(hook_of("sync", log, "b"))
        await on_commit(hook_of("partial", log, "c"))
    # then
    assert log == ["a", "b", "c"]


async def test_no_hook_runs_when_the_commit_fails(execenv):
    # given
    log = []
    execenv.default.queue(DatabaseError("deferred constraint"))
    # when
    error = await raised_by(block_with_hooks((hook_of("sync", log, "a"), False)))
    # then
    assert type(error) is DatabaseError
    assert str(error) == "deferred constraint"
    assert log == []


async def test_no_hook_runs_when_the_block_rolls_back(execenv):
    # given
    log = []
    # when / then
    with pytest.raises(ValueError, match="block failed"):
        await block_with_hooks((hook_of("sync", log, "a"), False), error=ValueError("block failed"))
    assert log == []


async def test_hooks_run_after_the_pin_returned_its_connection(execenv):
    # given
    seen = Seen()
    # when
    async with async_atomic():
        await on_commit(observing_hook(execenv, seen))
    # then: the hook sees a borrowed executor and nothing of the block in flight
    assert (seen.pinned, seen.in_flight, seen.released) == (False, 0, [True])


async def test_a_hook_that_queries_borrows_a_connection(execenv):
    # given
    seen = Seen()
    # when
    async with async_atomic():
        await on_commit(observing_hook(execenv, seen, query=True))
    # then
    assert (seen.rows, execenv.default.borrows) == ([(1,)], 2)


async def test_on_commit_inside_a_hook_runs_at_once(execenv):
    # given
    log = []
    # when
    async with async_atomic():
        await on_commit(registering_hook(log))
    # then
    assert log == ["inner", "outer"]


async def test_a_savepoint_rollback_drops_the_hooks_registered_under_it(execenv):
    # given
    log = []
    # when
    await hooks_around_a_savepoint_rollback(log)
    # then
    assert log == ["a", "c"]


async def test_a_released_savepoint_keeps_its_hooks_for_the_commit(execenv):
    # given
    log = []
    # when
    seen = await hooks_of_a_released_savepoint(log)
    # then
    assert seen == ["b"]


async def test_a_failing_robust_hook_is_logged_like_django_and_the_next_hook_runs(execenv, caplog):
    # given
    capture_django_logger(caplog)
    log = []
    # when
    async with async_atomic():
        await on_commit(failing_hook, robust=True)
        await on_commit(hook_of("sync", log, "b"))
    # then
    assert log == ["b"]
    assert on_commit_records(caplog) == [
        (
            DJANGO_LOGGER,
            "ERROR",
            AFTER_COMMIT_MESSAGE,
            "Error calling failing_hook in on_commit() during transaction (boom).",
            True,
        )
    ]


async def test_a_failing_hook_propagates_from_the_block_and_drops_the_remaining_hooks(execenv):
    # given
    log = []
    # when / then
    with pytest.raises(HookFailure):
        await block_with_hooks(
            (hook_of("sync", log, "a"), False),
            (failing_hook, False),
            (hook_of("sync", log, "c"), False),
        )
    assert log == ["a"]
    assert kinds(execenv) == ["begin", "commit"]


async def test_robust_never_swallows_a_cancellation_of_a_hook(execenv):
    # given
    log = []
    # when / then
    with pytest.raises(asyncio.CancelledError):
        await block_with_hooks((cancelling_hook, True), (hook_of("sync", log, "b"), True))
    assert log == []


async def test_on_commit_works_while_a_pinned_stream_is_open(execenv):
    # given
    log = []
    # when
    registered = await on_commit_with_an_open_stream(execenv, log)
    # then
    assert (registered.error, registered.inside, registered.after) == (None, [], ["a"])


async def test_a_recovered_release_failure_drops_the_inner_hooks_and_the_outer_block_commits(
    execenv,
):
    # when
    recovered = await release_failing_and_recovered(execenv)
    # then: the failed RELEASE never reached the connection; ROLLBACK TO and RELEASE did
    assert recovered.error is recovered.failure
    assert recovered.outer_error is None
    assert recovered.logged == [
        ("begin", None),
        ("savepoint", "s_x1"),
        ("rollback_to_savepoint", "s_x1"),
        ("release_savepoint", "s_x1"),
        ("commit", None),
    ]
    assert recovered.hooks == ["outer"]


async def test_hooks_of_a_block_on_another_alias_run_at_that_alias_outermost_exit(execenv):
    # when
    seen = await hooks_of_a_block_on_another_alias()
    # then: the other alias's hook ran while the default block was still open
    assert seen.after_other_block == ["other"]
    assert seen.after_default_block == ["other", "default"]

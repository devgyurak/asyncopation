"""The sync runner of `tests/support/sync_runner.py` serves the write requests of ADR-0013 Decision 7
on Django's own connection and transaction API (the reference the async runner is compared with):
a ROWCOUNT `Execute` with `cursor.rowcount` (`None` when EMPTY), `Atomic` with
`transaction.atomic`, `MarkForRollbackOnError` with `transaction.mark_for_rollback_on_error`,
`SendSignal` with `Signal.send`. As `run_core`, it drives each core inside the compile scope of the
alias's compile-only wrapper (opened through the registry); every statement still runs on Django's
own connection, no async driver executes one."""

from tests.support.engine.live_writes import sync_served


async def test_the_sync_runner_answers_a_rowcount_execute_with_the_cursor_rowcount(write_env):
    # when
    served = await sync_served("rowcount")
    # then
    assert served.result == served.expected
    assert served.result[1] > 0


async def test_the_sync_runner_answers_an_empty_rowcount_execute_with_none(write_env):
    # when
    served = await sync_served("empty")
    # then
    assert served.result is None


async def test_the_sync_runner_serves_atomic_with_django_s_atomic(write_env):
    # when
    served = await sync_served("atomic-failure")
    # then: the error of the second statement reached the core after Django's block rolled the
    # first one (a DELETE that succeeded) back
    assert served.result == "IntegrityError"
    assert (served.in_atomic_block, served.needs_rollback, served.rows_unchanged) == (
        False,
        False,
        True,
    )


async def test_the_sync_runner_serves_mark_for_rollback_on_error_with_django_s(write_env):
    # when
    served = await sync_served("mark-failure")
    # then
    assert served.result == "IntegrityError"
    assert (served.in_atomic_block, served.needs_rollback) == (True, True)


async def test_the_sync_runner_serves_send_signal_with_signal_send(write_env):
    # when
    served = await sync_served("signal")
    # then
    assert served.result == served.expected


async def test_the_sync_runner_drives_an_update_core_like_django_s_update(write_env):
    # when: an MTI update (pk pre-select, then the child and ancestor UPDATEs)
    served = await sync_served("update")
    # then
    assert served.result == served.expected
    assert served.result.result[1] > 0

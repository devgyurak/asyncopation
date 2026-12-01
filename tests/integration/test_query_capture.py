"""ADR-0005 integration Validation item (#9): `assert_num_queries` counts equal Django's
`assertNumQueries` for an atomic block with savepoints, run with `async_atomic` and, for the
executor's own control calls, on a pinned executor (`tests.support.capture.parity`); and the
documented differences, pinned: a call refused in a transaction marked for rollback, a block in a
`TestCase` transaction and a transaction whose connection the server ended
(`tests.support.capture.broken`)."""

import pytest

from harness.settings import VENDOR
from tests.support.capture.broken import BROKEN_CASES, broken_transaction
from tests.support.capture.parity import (
    REFUSED_CALLS,
    SCRIPT_FORMS,
    asserted_with_django_count,
    in_an_outer_transaction,
    parity,
    refused_in_a_marked_transaction,
    sync_orm_captured,
)

ENDINGS = pytest.mark.parametrize("rolled_back", [False, True], ids=["commit", "rollback"])
IN_EACH_FORM = pytest.mark.parametrize("form", SCRIPT_FORMS)


@IN_EACH_FORM
@ENDINGS
async def test_the_count_of_an_atomic_block_with_savepoints_equals_django(
    async_env, form, rolled_back
):
    # when
    result = await parity(form, rolled_back=rolled_back)
    # then
    assert result.async_count == result.sync_count == 10


@IN_EACH_FORM
@ENDINGS
async def test_the_captured_statement_types_follow_django_in_order(async_env, form, rolled_back):
    # when
    result = await parity(form, rolled_back=rolled_back)
    # then
    assert result.async_shapes == result.sync_shapes


@IN_EACH_FORM
@ENDINGS
async def test_assert_num_queries_with_django_count_passes(async_env, form, rolled_back):
    # when
    error = await asserted_with_django_count(form, rolled_back=rolled_back)
    # then
    assert error is None


async def test_the_sync_orm_run_in_a_thread_is_not_captured(async_env):
    # when: `Book.objects.count()` through `sync_to_async` inside the capture
    captured = await sync_orm_captured()
    # then
    assert captured.count > 0
    assert len(captured.capture) == 0


@pytest.mark.parametrize("call", REFUSED_CALLS)
async def test_a_call_in_a_transaction_marked_for_rollback_is_refused_on_both_sides(
    async_env, call
):
    # when: a read, a stream or a savepoint call after a nested block without a savepoint raised
    result = await refused_in_a_marked_transaction(call)
    # then
    assert result.sync_error == result.async_error == "TransactionManagementError"


@pytest.mark.parametrize(
    ("call", "sync_count", "async_shapes"),
    [
        ("read", 3, ["BEGIN", "ROLLBACK"]),
        ("stream", 3, ["BEGIN", "ROLLBACK"]),
        ("savepoint", 3, ["BEGIN", "ROLLBACK"]),
        ("release_savepoint", 4, ["BEGIN", "SAVEPOINT", "ROLLBACK"]),
        ("rollback_to_savepoint", 4, ["BEGIN", "SAVEPOINT", "ROLLBACK"]),
    ],
    ids=REFUSED_CALLS,
)
async def test_a_call_refused_in_a_marked_transaction_is_counted_by_django_only(
    async_env, call, sync_count, async_shapes
):
    # when: the call after a nested block without a savepoint raised (a RELEASE or ROLLBACK TO
    # goes to a savepoint made before)
    result = await refused_in_a_marked_transaction(call)
    # then: Django logs the refused call; async_atomic refuses it before any event (ADR-0011 D8)
    assert result.sync_count == sync_count
    assert result.async_shapes == async_shapes


@pytest.mark.parametrize(
    ("rolled_back", "counts"), [(False, (3, 3)), (True, (4, 3))], ids=["commit", "rollback"]
)
async def test_a_sync_atomic_in_a_test_case_transaction_is_a_savepoint(
    async_env, rolled_back, counts
):
    # when: Django's block runs inside an outer transaction, as in a `TestCase`
    result = await in_an_outer_transaction(rolled_back=rolled_back)
    # then: SAVEPOINT / ROLLBACK TO / RELEASE against BEGIN / ROLLBACK when the block rolls back
    assert (result.sync_count, result.async_count) == counts


# (Django's count, asyncopation's) for a block that ran one statement (reading its session id)
# before a second session ended its connection; `tests.support.capture.broken` has the cases.
BROKEN_COUNTS = {
    "postgresql": {
        "statement-uncaught": (4, 3),
        "statement-caught": (5, 3),
        "later-statement": (5, 3),
        "exit-commit": (4, 3),
        "exit-rollback": (3, 3),
    },
    "mysql": {
        "statement-uncaught": (5, 3),
        "statement-caught": (6, 3),
        "later-statement": (7, 3),
        "exit-commit": (5, 3),
        "exit-rollback": (4, 3),
    },
    "mariadb": {
        "statement-uncaught": (5, 3),
        "statement-caught": (6, 3),
        "later-statement": (7, 3),
        "exit-commit": (5, 3),
        "exit-rollback": (4, 3),
    },
}
# What Django logs after the block's BEGIN and first statement. On MySQL / MariaDB a statement
# sent on the lost connection is logged as `None` (mysqlclient's last executed query), and the
# reconnection as the block exits logs its `SET SESSION TRANSACTION ISOLATION LEVEL`.
DJANGO_BROKEN_TAILS = {
    "postgresql": {
        "statement-uncaught": ["SELECT", "ROLLBACK"],
        "statement-caught": ["SELECT", "COMMIT", "ROLLBACK"],
        "later-statement": ["SELECT", "COMMIT", "ROLLBACK"],
        "exit-commit": ["COMMIT", "ROLLBACK"],
        "exit-rollback": ["ROLLBACK"],
    },
    "mysql": {
        "statement-uncaught": ["NONE", "ROLLBACK", "SET"],
        "statement-caught": ["NONE", "COMMIT", "ROLLBACK", "SET"],
        "later-statement": ["NONE", "NONE", "COMMIT", "ROLLBACK", "SET"],
        "exit-commit": ["COMMIT", "ROLLBACK", "SET"],
        "exit-rollback": ["ROLLBACK", "SET"],
    },
    "mariadb": {
        "statement-uncaught": ["NONE", "ROLLBACK", "SET"],
        "statement-caught": ["NONE", "COMMIT", "ROLLBACK", "SET"],
        "later-statement": ["NONE", "NONE", "COMMIT", "ROLLBACK", "SET"],
        "exit-commit": ["COMMIT", "ROLLBACK", "SET"],
        "exit-rollback": ["ROLLBACK", "SET"],
    },
}
# asyncopation's captured types and the failed ones, on every backend: a statement that finds the
# loss breaks the transaction (nothing more is sent, a later call is refused before any event); a
# COMMIT or ROLLBACK that finds it first is sent and counted, failed.
OUR_BROKEN = {
    "statement-uncaught": (["BEGIN", "SELECT", "SELECT"], ["SELECT"]),
    "statement-caught": (["BEGIN", "SELECT", "SELECT"], ["SELECT"]),
    "later-statement": (["BEGIN", "SELECT", "SELECT"], ["SELECT"]),
    "exit-commit": (["BEGIN", "SELECT", "COMMIT"], ["COMMIT"]),
    "exit-rollback": (["BEGIN", "SELECT", "ROLLBACK"], ["ROLLBACK"]),
}


@pytest.mark.parametrize("case", BROKEN_CASES)
async def test_a_transaction_whose_connection_the_server_ended_counts_as_documented(
    async_env, case
):
    # when: a second session ends the block's own connection after its first statement
    result = await broken_transaction(case)
    # then: (Django's count, asyncopation's)
    assert result.counts == BROKEN_COUNTS[VENDOR][case]


@pytest.mark.parametrize("case", BROKEN_CASES)
async def test_django_logs_the_calls_it_tries_on_a_connection_the_server_ended(async_env, case):
    # when
    result = await broken_transaction(case)
    # then
    assert result.django.shapes[:2] == ["BEGIN", "SELECT"]
    assert result.django.shapes[2:] == DJANGO_BROKEN_TAILS[VENDOR][case]


@pytest.mark.parametrize("case", BROKEN_CASES)
async def test_async_atomic_counts_the_call_that_found_the_connection_ended(async_env, case):
    # when
    result = await broken_transaction(case)
    # then
    assert (result.ours.shapes, result.ours.failed) == OUR_BROKEN[case]

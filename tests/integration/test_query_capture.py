"""ADR-0005 integration Validation item (#9): `assert_num_queries` counts equal Django's
`assertNumQueries` for an atomic block with savepoints, run with `async_atomic` and, for the
executor's own control calls, on a pinned executor (`tests.support.capture.parity`); and the
documented differences, pinned: a call refused in a transaction marked for rollback, a block in a
`TestCase` transaction and a transaction whose connection the server ended
(`tests.support.capture.broken`)."""

import pytest

from harness.settings import VENDOR
from tests.support.capture.broken import BROKEN_CASES, broken_transaction, per_backend
from tests.support.capture.parity import (
    REFUSED_BY_DJANGO,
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
async def test_a_call_in_a_transaction_marked_for_rollback_is_refused(async_env, call):
    # when: a read, a stream or one of the three savepoint calls after a nested block without a
    # savepoint raised
    result = await refused_in_a_marked_transaction(call)
    # then
    assert result.async_error == "TransactionManagementError"
    assert result.sync_error == REFUSED_BY_DJANGO[call]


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
_MYSQL_FAMILY_COUNTS = {
    "statement-uncaught": (5, 3),
    "statement-caught": (6, 3),
    "later-statement": (7, 3),
    "stream-uncaught": (5, 3),
    "nested-release": (7, 4),
    "exit-commit": (5, 3),
    "exit-rollback": (4, 3),
}
BROKEN_COUNTS = {
    "postgresql": {
        "statement-uncaught": (4, 3),
        "statement-caught": (5, 3),
        "later-statement": (5, 3),
        "stream-uncaught": (4, 3),
        "nested-release": (5, 4),
        "exit-commit": (4, 3),
        "exit-rollback": (3, 3),
    },
    "oracle": {
        "statement-uncaught": (4, 3),
        "statement-caught": (5, 3),
        "later-statement": (6, 3),
        "stream-uncaught": (4, 3),
        "nested-release": (6, 5),
        "exit-commit": (4, 3),
        "exit-rollback": (3, 3),
    },
    "mysql": _MYSQL_FAMILY_COUNTS,
    "mariadb": _MYSQL_FAMILY_COUNTS,
}
# The statement types Django logs. On MySQL / MariaDB a call sent on the lost connection is logged
# as `None` (mysqlclient's last executed query) and the reconnection as the block exits logs its
# `SET SESSION TRANSACTION ISOLATION LEVEL`; on PostgreSQL psycopg refuses a later cursor before
# Django logs it, and `iterator()` in a transaction is a server-side cursor (`DECLARE`).
_MYSQL_FAMILY_SHAPES = {
    "statement-uncaught": ["BEGIN", "SELECT", "NONE", "ROLLBACK", "SET"],
    "statement-caught": ["BEGIN", "SELECT", "NONE", "COMMIT", "ROLLBACK", "SET"],
    "later-statement": ["BEGIN", "SELECT", "NONE", "NONE", "COMMIT", "ROLLBACK", "SET"],
    "stream-uncaught": ["BEGIN", "SELECT", "NONE", "ROLLBACK", "SET"],
    "nested-release": ["BEGIN", "SAVEPOINT", "SELECT", "NONE", "NONE", "ROLLBACK", "SET"],
    "exit-commit": ["BEGIN", "SELECT", "COMMIT", "ROLLBACK", "SET"],
    "exit-rollback": ["BEGIN", "SELECT", "ROLLBACK", "SET"],
}
DJANGO_BROKEN_SHAPES = {
    "postgresql": {
        "statement-uncaught": ["BEGIN", "SELECT", "SELECT", "ROLLBACK"],
        "statement-caught": ["BEGIN", "SELECT", "SELECT", "COMMIT", "ROLLBACK"],
        "later-statement": ["BEGIN", "SELECT", "SELECT", "COMMIT", "ROLLBACK"],
        "stream-uncaught": ["BEGIN", "SELECT", "DECLARE", "ROLLBACK"],
        "nested-release": ["BEGIN", "SAVEPOINT", "SELECT", "RELEASE SAVEPOINT", "ROLLBACK"],
        "exit-commit": ["BEGIN", "SELECT", "COMMIT", "ROLLBACK"],
        "exit-rollback": ["BEGIN", "SELECT", "ROLLBACK"],
    },
    "oracle": {
        "statement-uncaught": ["BEGIN", "SELECT", "SELECT", "ROLLBACK"],
        "statement-caught": ["BEGIN", "SELECT", "SELECT", "COMMIT", "ROLLBACK"],
        "later-statement": ["BEGIN", "SELECT", "SELECT", "SELECT", "COMMIT", "ROLLBACK"],
        "stream-uncaught": ["BEGIN", "SELECT", "SELECT", "ROLLBACK"],
        "nested-release": [
            "BEGIN",
            "SAVEPOINT",
            "SELECT",
            "RELEASE SAVEPOINT",
            "COMMIT",
            "ROLLBACK",
        ],
        "exit-commit": ["BEGIN", "SELECT", "COMMIT", "ROLLBACK"],
        "exit-rollback": ["BEGIN", "SELECT", "ROLLBACK"],
    },
    "mysql": _MYSQL_FAMILY_SHAPES,
    "mariadb": _MYSQL_FAMILY_SHAPES,
}
# asyncopation's captured types and the failed ones, on every backend: a call of the block other
# than its outermost COMMIT / ROLLBACK that finds the loss breaks the transaction (nothing more is
# sent, a later call is refused before any event); a COMMIT or ROLLBACK that finds it first is
# sent and counted, failed.
OUR_BROKEN = {
    "statement-uncaught": (["BEGIN", "SELECT", "SELECT"], ["SELECT"]),
    "statement-caught": (["BEGIN", "SELECT", "SELECT"], ["SELECT"]),
    "later-statement": (["BEGIN", "SELECT", "SELECT"], ["SELECT"]),
    "stream-uncaught": (["BEGIN", "SELECT", "SELECT"], ["SELECT"]),
    "nested-release": (
        ["BEGIN", "SAVEPOINT", "SELECT", "RELEASE SAVEPOINT"],
        ["RELEASE SAVEPOINT"],
    ),
    "exit-commit": (["BEGIN", "SELECT", "COMMIT"], ["COMMIT"]),
    "exit-rollback": (["BEGIN", "SELECT", "ROLLBACK"], ["ROLLBACK"]),
}
# The release sends nothing on Oracle, so there the COMMIT finds the loss.
_LOST_AT_THE_COMMIT = (
    ["BEGIN", "SAVEPOINT", "SELECT", "RELEASE SAVEPOINT", "COMMIT"],
    ["COMMIT"],
)
OUR_BROKEN |= {"oracle": {"nested-release": _LOST_AT_THE_COMMIT}}.get(VENDOR, {})
# The error that leaves the block (Django's, asyncopation's): a block that caught the statement's
# error and exits normally ends with Django's failed COMMIT, and with `async_atomic`'s
# `TransactionManagementError` for a broken block that exits without an exception (ADR-0011
# Decision 7).
BROKEN_ERRORS = {
    "statement-uncaught": ("OperationalError", "OperationalError"),
    "statement-caught": ("OperationalError", "TransactionManagementError"),
    "later-statement": ("OperationalError", "TransactionManagementError"),
    "stream-uncaught": ("OperationalError", "OperationalError"),
    "nested-release": ("OperationalError", "OperationalError"),
    "exit-commit": ("OperationalError", "OperationalError"),
    "exit-rollback": ("ScenarioError", "ScenarioError"),
}
# On Oracle a lost connection is Django's `DatabaseError`, and its COMMIT on the closed one an `InterfaceError`.
_ORACLE_ERRORS = {
    "statement-uncaught": ("DatabaseError", "DatabaseError"),
    "statement-caught": ("InterfaceError", "TransactionManagementError"),
    "later-statement": ("InterfaceError", "TransactionManagementError"),
    "stream-uncaught": ("DatabaseError", "DatabaseError"),
    "nested-release": ("DatabaseError", "DatabaseError"),
    "exit-commit": ("DatabaseError", "DatabaseError"),
}
BROKEN_ERRORS |= {"oracle": _ORACLE_ERRORS}.get(VENDOR, {})


@pytest.mark.parametrize(("case", "counts"), per_backend(BROKEN_COUNTS))
async def test_a_transaction_whose_connection_the_server_ended_counts_as_documented(
    async_env, case, counts
):
    # when: a second session ends the block's own connection after its first statement
    result = await broken_transaction(case)
    # then: (Django's count, asyncopation's)
    assert result.counts == counts


@pytest.mark.parametrize(("case", "shapes"), per_backend(DJANGO_BROKEN_SHAPES))
async def test_django_logs_the_calls_it_tries_on_a_connection_the_server_ended(
    async_env, case, shapes
):
    # when
    result = await broken_transaction(case)
    # then
    assert result.django.shapes == shapes


@pytest.mark.parametrize("case", BROKEN_CASES)
async def test_async_atomic_counts_the_call_that_found_the_connection_ended(async_env, case):
    # when
    result = await broken_transaction(case)
    # then
    assert (result.ours.shapes, result.ours.failed) == OUR_BROKEN[case]


@pytest.mark.parametrize("case", BROKEN_CASES)
async def test_a_transaction_whose_connection_the_server_ended_raises_the_documented_error(
    async_env, case
):
    # when
    result = await broken_transaction(case)
    # then: (Django's, asyncopation's)
    assert (result.django.error, result.ours.error) == BROKEN_ERRORS[case]

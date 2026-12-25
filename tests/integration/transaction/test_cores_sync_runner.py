"""The `async_atomic` enter / exit cores, served on Django's sync connection by the sync control
runner, track Django's own `transaction.atomic` step by step (ADR-0011 Validation, differential;
cases from Django's tests/transactions and tests/transaction_hooks).

No async driver is involved; they run on every backend."""

import pytest

from tests.support.transaction.live_cores import CORE_CASES, Step, core_trace

CASES = sorted(CORE_CASES)


@pytest.mark.parametrize("name", CASES)
async def test_cores_keep_the_savepoint_ids_of_django_atomic_after_each_step(readonly_db, name):
    # when
    trace = await core_trace(name)
    # then
    assert trace.column("ours", "savepoint_ids") == trace.column("django", "savepoint_ids")


@pytest.mark.parametrize("name", CASES)
async def test_cores_keep_the_rollback_mark_of_django_atomic_after_each_step(readonly_db, name):
    # when
    trace = await core_trace(name)
    # then
    assert trace.column("ours", "needs_rollback") == trace.column("django", "needs_rollback")


@pytest.mark.parametrize("name", CASES)
async def test_cores_keep_the_pending_hooks_of_django_atomic_after_each_step(readonly_db, name):
    # when
    trace = await core_trace(name)
    # then
    assert trace.column("ours", "pending") == trace.column("django", "pending")


@pytest.mark.parametrize("name", CASES)
async def test_cores_run_the_hooks_django_atomic_runs(readonly_db, name):
    # when
    trace = await core_trace(name)
    # then
    assert trace.column("ours", "ran") == trace.column("django", "ran")


@pytest.mark.parametrize("name", CASES)
async def test_cores_raise_at_the_steps_where_django_atomic_raises(readonly_db, name):
    # when
    trace = await core_trace(name)
    # then
    assert trace.column("ours", "error") == trace.column("django", "error")


@pytest.mark.parametrize("name", CASES)
async def test_cores_send_the_transaction_statements_django_atomic_sends(readonly_db, name):
    # when
    trace = await core_trace(name)
    # then
    assert trace.ours_controls == trace.django_controls


@pytest.mark.parametrize("name", CASES)
async def test_cores_run_as_many_queries_as_django_atomic(readonly_db, name):
    # when
    trace = await core_trace(name)
    # then
    assert trace.ours_queries == trace.django_queries


@pytest.mark.parametrize(
    ("name", "queries"), [("commit", 2), ("nested-commit-rollback", 5)], ids=["commit", "nested"]
)
async def test_cores_run_the_queries_django_atomic_runs(readonly_db, name, queries):
    # when
    trace = await core_trace(name)
    # then: BEGIN, COMMIT; BEGIN, SAVEPOINT, ROLLBACK TO, RELEASE, COMMIT
    assert trace.django_queries == (("default", queries),)
    assert trace.ours_queries == trace.django_queries


async def test_cores_trace_a_rolled_back_savepoint_then_a_commit_step_by_step(readonly_db):
    # when
    trace = await core_trace("nested-commit-rollback")
    # then: (savepoint ids, needs_rollback, pending hooks, hooks run, error) after each step
    assert trace.ours == [
        Step((), False, (), (), None),  # enter
        Step((), False, ("a",), (), None),  # hook:a
        Step(("sid",), False, ("a",), (), None),  # enter
        Step(("sid",), False, ("a", "b"), (), None),  # hook:b
        Step((), False, ("a",), (), None),  # exit:error - b dropped with its savepoint
        Step((), False, (), ("a",), None),  # exit - committed, a ran
    ]

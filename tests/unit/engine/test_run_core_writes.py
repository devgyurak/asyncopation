"""`run_core` serves the write requests of ADR-0013 Decision 7 over the gated recording driver:
`Execute` of a ROWCOUNT statement, `Atomic` and `MarkForRollbackOnError` (a nested `run_core` inside
the block), `Scopeless` and `SendSignal` (outside `compile_scope`)."""

import pytest

from asyncopation import ConcurrentQueryError
from asyncopation.engine.runner import Atomic, MarkForRollbackOnError, Scopeless
from asyncopation.testing import ExecResult
from harness.catalog.models import Book
from tests.support.engine.catalog import BOOK_ROWS
from tests.support.engine.write_runs import (
    asking,
    atomic_cancelled_in_flight,
    catching,
    catching_delete,
    delete_books,
    delete_nothing,
    evaluating,
    kinds_probe,
    mark_cancelled_in_flight,
    marked_from_gather_child,
    marked_in_block,
    needs_rollback_probe,
    outer_viewing,
    receiver_pairs,
    run,
    run_in_block,
    scopeless_books,
    send_signal,
    signal_cancelled_while_a_receiver_waits,
    swallowing_marked,
    viewing,
)

SAVEPOINT_ROLLED_BACK = [
    "begin",
    "savepoint",
    "execute",
    "rollback_to_savepoint",
    "release_savepoint",
    "commit",
]


# --------------------------------------------------------------------------- ROWCOUNT
async def test_run_core_answers_a_rowcount_execute_with_the_driver_s_rowcount(compile_env):
    # when
    outcome = await run(compile_env, delete_books(), ExecResult(rowcount=4))
    # then
    assert (outcome.result, outcome.kinds) == (4, ["execute"])


async def test_run_core_answers_an_empty_rowcount_execute_with_none_and_no_statement(compile_env):
    # when
    outcome = await run(compile_env, delete_nothing())
    # then
    assert (outcome.result, outcome.error, outcome.kinds) == (None, None, [])


async def test_run_core_throws_a_failed_rowcount_statement_into_the_core(compile_env):
    # when
    outcome = await run(compile_env, catching_delete(), ValueError("boom"))
    # then
    assert (outcome.result, outcome.kinds) == ("caught ValueError", ["execute"])


# --------------------------------------------------------------------------- Atomic
@pytest.mark.parametrize("savepoint", [True, False], ids=["savepoint", "no-savepoint"])
async def test_an_outermost_atomic_request_runs_its_core_in_one_transaction(compile_env, savepoint):
    # when
    outcome = await run(
        compile_env, asking(Atomic(delete_books(), savepoint)), ExecResult(rowcount=2)
    )
    # then
    assert (outcome.result, outcome.kinds) == (2, ["begin", "execute", "commit"])


async def test_a_nested_atomic_request_runs_its_core_in_a_savepoint(compile_env):
    # when
    outcome = await run_in_block(
        compile_env, asking(Atomic(delete_books(), True)), ExecResult(rowcount=2)
    )
    # then
    assert outcome.result == 2
    assert outcome.kinds == ["begin", "savepoint", "execute", "release_savepoint", "commit"]


async def test_a_nested_atomic_request_without_savepoint_merges_into_the_outer_block(compile_env):
    # when
    outcome = await run_in_block(
        compile_env, asking(Atomic(delete_books(), False)), ExecResult(rowcount=2)
    )
    # then
    assert (outcome.result, outcome.kinds) == (2, ["begin", "execute", "commit"])


async def test_the_nested_run_of_an_atomic_request_sees_the_pinned_executor_and_no_autocommit(
    compile_env,
):
    # when
    outcome = await run(compile_env, outer_viewing(Atomic(viewing())))
    # then: (pinned, autocommit) inside the block; the outer run compiles in autocommit again
    assert outcome.result == ((True, False), True)


async def test_an_atomic_failure_is_thrown_into_the_core_after_the_block_rolled_back(compile_env):
    # when
    outcome = await run(
        compile_env, catching(Atomic(delete_books()), kinds_probe(compile_env)), ValueError("boom")
    )
    # then: the block is gone (not pinned) and its ROLLBACK was sent before the core saw the error
    assert outcome.result == ("ValueError", (False, ["begin", "execute", "rollback"]))


async def test_an_atomic_failure_the_core_does_not_handle_propagates(compile_env):
    # when
    outcome = await run(compile_env, asking(Atomic(delete_books())), ValueError("boom"))
    # then
    assert (outcome.error_type, str(outcome.error)) == ("ValueError", "boom")
    assert outcome.kinds == ["begin", "execute", "rollback"]


async def test_a_failed_atomic_request_without_savepoint_marks_the_outer_block(compile_env):
    # when
    marked = await marked_in_block(
        compile_env, asking(Atomic(delete_books(), False)), ValueError("boom")
    )
    # then
    assert (marked.needs_rollback, marked.rollback_exc_is_the_error) == (True, True)
    assert marked.exit_error == "TransactionManagementError"


async def test_a_failed_atomic_request_with_savepoint_leaves_the_outer_block_unmarked(compile_env):
    # when
    marked = await marked_in_block(
        compile_env, asking(Atomic(delete_books(), True)), ValueError("boom")
    )
    # then: the savepoint was rolled back (and released, as Django does), the outer block commits
    assert (type(marked.error).__name__, marked.needs_rollback) == ("ValueError", False)
    assert marked.exit_error is None
    assert marked.kinds == SAVEPOINT_ROLLED_BACK


async def test_a_type_error_of_the_nested_runner_is_thrown_into_the_core_after_the_rollback(
    compile_env,
):
    # when: the nested core yields a request `run_core` refuses
    outcome = await run(compile_env, catching(Atomic(evaluating()), kinds_probe(compile_env)))
    # then
    assert outcome.result == ("TypeError", (False, ["begin", "rollback"]))


async def test_a_nested_core_that_swallows_a_marked_error_gets_the_block_s_exit_error(
    compile_env,
):
    # when: the block is left marked without an exception (ADR-0011 Decision 7)
    outcome = await run(
        compile_env, catching(Atomic(swallowing_marked()), kinds_probe(compile_env)), ValueError()
    )
    # then
    assert outcome.result == (
        "TransactionManagementError",
        (False, ["begin", "execute", "rollback"]),
    )


async def test_a_cancelled_atomic_request_closes_both_cores_and_rolls_back(compile_env):
    # when
    cancelled = await atomic_cancelled_in_flight(compile_env)
    # then: the nested core is closed, the block rolls back, then the outer core is closed (the
    # held statement never reached the recording driver's log)
    assert cancelled.cancelled is True
    assert cancelled.log == ["inner closed after begin", "outer closed after rollback"]
    assert cancelled.kinds == ["begin", "rollback"]
    assert cancelled.in_flight == 0


# --------------------------------------------------------------------------- MarkForRollbackOnError
async def test_a_mark_request_answers_the_result_of_its_core(compile_env):
    # when
    outcome = await run(
        compile_env, asking(MarkForRollbackOnError(delete_books())), ExecResult(rowcount=3)
    )
    # then
    assert (outcome.result, outcome.kinds) == (3, ["execute"])


async def test_a_failed_mark_request_marks_the_block_with_the_error(compile_env):
    # when
    marked = await marked_in_block(
        compile_env, asking(MarkForRollbackOnError(delete_books())), ValueError("boom")
    )
    # then
    assert type(marked.error) is ValueError
    assert (marked.needs_rollback, marked.rollback_exc_is_the_error) == (True, True)


async def test_a_failed_mark_request_is_thrown_into_the_core(compile_env):
    # when
    marked = await marked_in_block(
        compile_env,
        catching(MarkForRollbackOnError(delete_books()), needs_rollback_probe()),
        ValueError("boom"),
    )
    # then: the block was marked before the core saw the error; its exit raises (D3)
    assert marked.result == ("ValueError", True)
    assert (marked.needs_rollback, marked.exit_error) == (True, "TransactionManagementError")


async def test_a_successful_mark_request_leaves_the_block_unmarked(compile_env):
    # when
    marked = await marked_in_block(
        compile_env, asking(MarkForRollbackOnError(delete_books())), ExecResult(rowcount=3)
    )
    # then
    assert (marked.result, marked.needs_rollback, marked.exit_error) == (3, False, None)


async def test_a_failed_mark_request_outside_a_block_only_propagates(compile_env):
    # when
    outcome = await run(
        compile_env, asking(MarkForRollbackOnError(delete_books())), ValueError("boom")
    )
    # then
    assert (outcome.error_type, outcome.kinds) == ("ValueError", ["execute"])


async def test_a_mark_request_in_a_gather_child_never_marks_the_parent(compile_env):
    # when
    marked = await marked_from_gather_child(
        compile_env, asking(MarkForRollbackOnError(delete_books()))
    )
    # then
    assert type(marked.error) is ConcurrentQueryError
    assert (marked.needs_rollback, marked.exit_error) == (False, None)


async def test_a_cancelled_mark_request_closes_both_cores_and_marks_nothing(compile_env):
    # when
    outcome = await mark_cancelled_in_flight(compile_env)
    # then: the block's state was read after the cancellation (its `finally` ran) and is unmarked
    assert outcome.run.cancelled is True
    assert outcome.run.log == ["inner closed", "outer closed"]
    assert (outcome.finally_ran, outcome.marked) == (True, False)


async def test_a_cancelled_mark_request_rolls_the_block_back_and_leaves_nothing_in_flight(
    compile_env,
):
    # when
    outcome = await mark_cancelled_in_flight(compile_env)
    # then
    assert (outcome.run.kinds, outcome.run.in_flight) == (["begin", "rollback"], 0)


# --------------------------------------------------------------------------- Scopeless
async def test_a_scopeless_request_runs_its_core_outside_the_compile_scope(compile_env):
    # when
    outcome = await run(compile_env, asking(Scopeless(scopeless_books())), list(BOOK_ROWS))
    # then
    assert outcome.result == ([1, 2, 3], False)
    assert outcome.kinds == ["fetch_all"]


async def test_a_scopeless_request_in_a_block_reads_on_its_connection(compile_env):
    # when
    outcome = await run(
        compile_env, asking(Atomic(asking(Scopeless(scopeless_books())))), list(BOOK_ROWS)
    )
    # then
    assert outcome.result == ([1, 2, 3], False)
    assert (outcome.kinds, compile_env.default.borrows) == (["begin", "fetch_all", "commit"], 1)


async def test_an_error_of_a_scopeless_request_is_thrown_into_the_core(compile_env):
    # when
    outcome = await run(
        compile_env, catching(Scopeless(scopeless_books()), lambda: "after"), ValueError("boom")
    )
    # then
    assert outcome.result == ("ValueError", "after")


async def test_a_cancelled_scopeless_request_closes_every_core_and_rolls_back(compile_env):
    # when
    cancelled = await atomic_cancelled_in_flight(compile_env, in_scopeless=True)
    # then
    assert (cancelled.cancelled, cancelled.in_flight) == (True, 0)
    assert cancelled.log == [
        "load closed after begin",
        "inner closed after begin",
        "outer closed after rollback",
    ]


# --------------------------------------------------------------------------- SendSignal
@pytest.mark.parametrize("kind", ["async", "sync"])
async def test_a_send_signal_request_answers_the_receivers_and_their_responses(compile_env, kind):
    # when
    record = await send_signal(compile_env, kind)
    # then
    assert record.answer == receiver_pairs(record)


async def test_a_send_signal_request_without_receivers_answers_an_empty_list(compile_env):
    # when
    record = await send_signal(compile_env, "none")
    # then
    assert (record.answer, record.error) == ([], None)


@pytest.mark.parametrize("kind", ["async", "sync"])
async def test_a_send_signal_request_passes_the_sender_and_the_named_arguments(compile_env, kind):
    # when
    record = await send_signal(compile_env, kind, {"origin": "qs", "using": "default"})
    # then
    assert len(record.calls) == 1
    assert record.calls[0]["sender"] is Book
    assert (record.calls[0]["origin"], record.calls[0]["using"]) == ("qs", "default")


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        # no compile-scope connection entry, and the scope's AUTOCOMMIT (False in this pinned run)
        # is not set around the receiver
        pytest.param("async", (False, True), id="async"),
        # a sync receiver runs in asgiref's worker thread: only the copied ContextVar tells
        pytest.param("sync", True, id="sync"),
    ],
)
async def test_a_send_signal_request_runs_its_receivers_outside_the_compile_scope(
    compile_env, kind, expected
):
    # when
    record = await send_signal(compile_env, kind)
    # then: receivers are user code
    assert record.in_scope == [expected]


@pytest.mark.parametrize("kind", ["failing", "failing-sync"], ids=["async", "sync"])
async def test_a_receiver_s_error_is_thrown_into_the_core(compile_env, kind):
    # when
    record = await send_signal(compile_env, kind, catch=True)
    # then
    assert record.answer == ("ValueError", None)


@pytest.mark.parametrize("kind", ["failing", "failing-sync"], ids=["async", "sync"])
async def test_a_receiver_s_error_the_core_does_not_handle_propagates(compile_env, kind):
    # when
    record = await send_signal(compile_env, kind)
    # then
    assert (type(record.error), str(record.error)) == (ValueError, "receiver failed")


@pytest.mark.parametrize("kind", ["none", "async", "two-async"])
async def test_a_send_signal_request_without_sync_receivers_makes_no_thread_hop(
    compile_env, no_thread_hop, kind
):
    # when: `Signal.asend` returns early without receivers and runs async ones on the loop
    record = await send_signal(compile_env, kind)
    # then
    assert (record.error, record.answer) == (None, receiver_pairs(record))


async def test_the_thread_hop_tripwire_catches_a_sync_receiver(compile_env, no_thread_hop):
    # when: the control case of the test above (a sync receiver is the one thread hop)
    record = await send_signal(compile_env, "sync")
    # then
    assert (type(record.error), str(record.error)) == (AssertionError, "unexpected sync_to_async")


async def test_a_run_cancelled_while_a_real_receiver_waits_closes_the_core(compile_env):
    # when: Signal.asend runs the async receiver in a TaskGroup child
    cancelled = await signal_cancelled_while_a_receiver_waits(compile_env)
    # then
    assert (cancelled.cancelled, cancelled.log) == (True, ["closed"])
    assert (cancelled.receiver_cancelled, cancelled.in_flight) == (True, 0)

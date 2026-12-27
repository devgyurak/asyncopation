"""``rolled_back()`` on the live database (ADR-0025): what a test sees, that nothing of it stays, and that losing its
transaction is told."""

import asyncio

import pytest
from django.db import Error

from asyncopation.testing.rollback_driver import TransactionLost
from tests.support.backends import (
    DEFERRED_CONSTRAINT_CHECKS_ONLY,
    MYSQL_FAMILY_ONLY,
    NO_DEFERRED_CONSTRAINT_CHECKS_ONLY,
    NOT_ON_ORACLE,
    ORACLE_ONLY,
    POSTGRESQL_ONLY,
)
from tests.support.rollback.live import (
    CALLS_OF_A_BLOCK,
    Difference,
    Violation,
    both_aliases,
    cancelled_in_call,
    discarded_under_a_statement,
    immediate_constraint,
    leave_during_a_statement,
    lose,
    lost_in_a_block,
    query_from_another_loop,
    query_of_another_alias,
    request,
    rows_of,
    swallowed_error,
    update_in_the_body_of_aiterator,
    wrong_foreign_key,
)
from tests.support.transaction.live_scenarios import SCENARIOS, atomic_differential


@pytest.mark.parametrize(
    ("step", "expected"),
    [
        ("setup task", ["setup", "test"]),
        ("gather", ["g0", "g1", "g2", "g3", "g4", "g5", "g6", "g7", "g8", "g9"]),
        ("blocks of a task group", ["b0", "b1", "b2"]),
        ("empty context", ["empty"]),
        ("durable block with a hook", ["block", "hook"]),
        ("failed statement", ["a", "b"]),
        ("failed block", ["a"]),
        ("stream with writes", ["n1", "n2", "n3", "n4", "n5"]),
        ("stream left early", ["after it", "in the block"]),
        ("stream open at the end of a block", ["after it", "in the block"]),
        ("interceptor", ["a", "audit"]),
        ("close and setup", ["a", "b", "c"]),
        ("cancelled waiter", ["a", "b"]),
    ],
)
async def test_every_query_of_the_loop_is_in_the_transaction_of_the_test(table, step, expected):
    # when
    seen = await rows_of(step, table)
    # then
    assert seen.inside == expected
    # another session saw nothing, and nothing stays
    assert seen.outside == []
    assert seen.after == []


async def test_a_failed_array_outside_a_block_leaves_no_row(table):
    # when: the last of three rows violates the key
    seen = await rows_of("failed array", table)
    # then: as in production, where the statements of one array are committed together
    assert seen.inside == ["c"]
    assert seen.after == []


@pytest.mark.parametrize("name", sorted(SCENARIOS))
async def test_a_block_behaves_as_django_s_does_in_production(table, name):
    # when
    result = await atomic_differential(name, table, in_a_test=True)
    # then: rows, hooks in their order, and the queries that are counted
    assert result.async_.rows == result.sync.rows
    assert result.async_.hooks == result.sync.hooks
    assert result.async_.controls == result.sync.controls
    assert result.async_.queries == result.sync.queries


@DEFERRED_CONSTRAINT_CHECKS_ONLY
@pytest.mark.parametrize("after_a_block", [False, True])
@pytest.mark.parametrize(
    ("in_a_block", "expected"),
    [
        (True, Violation("IntegrityError", statement_returned=True, left=0)),
        (False, Violation("IntegrityError", statement_returned=False, left=0)),
    ],
)
async def test_a_deferred_constraint_raises_where_production_checks_it(
    own_write_env, in_a_block, after_a_block, expected
):
    # when
    production, test = await wrong_foreign_key(in_a_block=in_a_block, after_a_block=after_a_block)
    # then
    assert test == production == expected


@NO_DEFERRED_CONSTRAINT_CHECKS_ONLY
@pytest.mark.parametrize("in_a_block", [True, False])
async def test_a_constraint_raises_at_its_statement(own_write_env, in_a_block):
    # when
    production, test = await wrong_foreign_key(in_a_block=in_a_block, after_a_block=False)
    # then
    assert test == production == Violation("IntegrityError", statement_returned=False, left=0)


@POSTGRESQL_ONLY
async def test_a_block_that_swallowed_a_database_error_raises_at_its_end(table):
    # when: production sends COMMIT, which the server turns into a ROLLBACK without an error
    found = await swallowed_error(table)
    # then
    assert found == Difference(None, "end", "InternalError", "end")


@DEFERRED_CONSTRAINT_CHECKS_ONLY
async def test_a_constraint_that_is_initially_immediate_raises_at_the_end_of_a_block(table):
    # when
    found = await immediate_constraint(table)
    # then: in production at the statement
    assert found == Difference("IntegrityError", "statement", "IntegrityError", "end")


async def test_the_body_of_aiterator_may_write(own_write_env):
    # when
    inside, after = await update_in_the_body_of_aiterator()
    # then
    assert inside == [
        "rolled-back 0!",
        "rolled-back 1!",
        "rolled-back 2!",
        "rolled-back 3!",
        "rolled-back 4!",
    ]
    assert after == []


async def test_a_connection_that_is_discarded_under_a_statement_is_not_used_again(table):
    # when
    found = await discarded_under_a_statement(table)
    # then: the statement ends, although the server goes on with it
    assert isinstance(found.error, Error)  # its class is not promised
    assert found.is_another_session
    assert found.committed == []


@pytest.mark.parametrize("number", range(1, CALLS_OF_A_BLOCK + 1))
async def test_a_cancel_in_any_call_of_a_block_leaves_nothing(table, number):
    # when
    found = await cancelled_in_call(table, number)
    # then
    assert isinstance(found.error, asyncio.CancelledError)
    assert found.calls == [False] * (number - 1) + [True]
    # it is told, to the next query and at the end
    assert isinstance(found.later, TransactionLost)
    assert isinstance(found.leaving, TransactionLost)
    assert found.stayed == []
    assert found.next_test == ["next"]


@pytest.mark.parametrize("how", ["cancelled statement", "terminated session"])
async def test_a_lost_connection_ends_the_test_and_leaves_nothing(table, how):
    # when
    lost = await lose(how, table)
    # then
    assert lost.first is not None
    assert isinstance(lost.later, TransactionLost)
    assert isinstance(lost.leaving, TransactionLost)
    assert "may have stayed" not in str(lost.leaving)
    assert lost.after == ["x", "y"]
    # the next test has a working connection
    assert lost.next_test == ["next"]


@MYSQL_FAMILY_ONLY
@pytest.mark.parametrize("how", ["failed CREATE TABLE", "deadlock"])
async def test_a_failed_statement_that_ended_the_transaction_is_noticed_at_once(table, how):
    # when
    lost = await lose(how, table)
    # then: the statement raised its own error, and nothing runs after it
    assert not isinstance(lost.first, TransactionLost)
    assert isinstance(lost.later, TransactionLost)
    assert lost.later.__cause__ is lost.first
    assert "may have stayed" in str(lost.leaving)
    assert lost.next_test == ["next"]


@ORACLE_ONLY
@pytest.mark.parametrize("how", ["CREATE TABLE", "failed CREATE TABLE", "raw COMMIT"])
async def test_oracle_tells_a_hidden_commit_when_the_test_ends(table, how):
    # when
    lost = await lose(how, table)
    # then: the session goes on, in a new transaction
    assert lost.later is None
    assert isinstance(lost.leaving, TransactionLost)
    assert "may have stayed" in str(lost.leaving)
    assert lost.after == ["test", "x", "y"]
    assert lost.next_test == ["next"]


@NOT_ON_ORACLE
async def test_a_raw_commit_is_told_with_the_rows_that_it_left(table):
    # when
    lost = await lose("raw COMMIT", table)
    # then
    assert isinstance(lost.leaving, TransactionLost)
    assert "may have stayed" in str(lost.leaving)
    assert lost.after == ["test", "x", "y"]
    assert lost.next_test == ["next"]


@NO_DEFERRED_CONSTRAINT_CHECKS_ONLY
async def test_a_hidden_commit_of_ddl_is_told_when_the_test_ends(table):
    # when
    lost = await lose("CREATE TABLE", table)
    # then
    assert lost.first is None
    assert isinstance(lost.leaving, TransactionLost)
    assert lost.after == ["test", "x", "y"]


@pytest.mark.parametrize(
    ("how", "first"),
    [
        pytest.param("CREATE TABLE", "NoneType", marks=POSTGRESQL_ONLY),
        pytest.param("failed CREATE TABLE", "ProgrammingError", marks=POSTGRESQL_ONLY),
        pytest.param("deadlock", "OperationalError", marks=POSTGRESQL_ONLY),
        pytest.param("deadlock", "DatabaseError", marks=ORACLE_ONLY),
    ],
)
async def test_what_does_not_end_the_transaction_is_no_loss(table, how, first):
    # when
    lost = await lose(how, table)
    # then
    assert type(lost.first).__name__ == first
    assert lost.later is None
    assert lost.leaving is None
    assert lost.after == ["x", "y"]


async def test_a_block_that_lost_the_transaction_runs_no_hook(table):
    # when: it caught the timeout, and was left without an error
    error, ran = await lost_in_a_block(table)
    # then
    assert type(error).__name__ == "TransactionManagementError"
    assert ran == []


async def test_leaving_stops_a_statement_that_the_test_did_not_await(table):
    # when
    error, after, in_flight = await leave_during_a_statement(table)
    # then
    assert isinstance(error, TransactionLost)
    assert "'left running'" in str(error)
    assert after == []
    assert in_flight == 0


async def test_a_query_of_an_alias_that_was_not_named_raises(two_aliases):
    # when
    error, after = await query_of_another_alias(two_aliases)
    # then
    assert isinstance(error, RuntimeError)
    assert "rolled_back(..., 'other')" in str(error)
    assert after == []


async def test_each_alias_has_a_transaction_of_its_own(two_aliases):
    # when
    own, other, after = await both_aliases(two_aliases)
    # then
    assert own == ["default"]
    assert other == ["other"]
    assert after == []


async def test_a_query_from_another_event_loop_raises(table):
    # when
    error, after = await query_from_another_loop(table)
    # then
    assert isinstance(error, RuntimeError)
    assert "in another event loop" in str(error)
    assert after == []


@pytest.mark.parametrize(
    "client", ["AsyncClient", "synchronous middleware", "ApplicationCommunicator"]
)
async def test_a_request_is_in_the_transaction_of_the_test(own_write_env, client):
    # when
    requested = await request(client)
    # then
    assert requested.status == 201
    assert requested.inside == 1
    assert requested.outside == requested.after == 0

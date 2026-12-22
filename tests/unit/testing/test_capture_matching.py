"""How `capture_queries()` matches a `query_finished` event to its entry (ADR-0005 Decision 7,
issue #9): by the identity of the `sql`, `params` and `queue_time` objects and by `many`. Calls on
pinned connections share the `queue_time` object `0.0`, so overlapping pinned calls of sibling
tasks are told apart by the other three."""

from tests.support.capture.scenarios import (
    FIRST_PARAMS,
    INSERT,
    SECOND_PARAMS,
    SELECT,
    UPDATE,
    observed_alongside,
    pinned_siblings_execute_and_execute_many,
    pinned_siblings_with_different_params,
    pinned_siblings_with_different_sql,
    rowcounts_of,
    sqls_of,
)


async def test_overlapping_pinned_calls_with_different_sql_keep_their_own_rowcount(execenv):
    # when: the first one waits at the driver while the second one reads three rows
    run = await pinned_siblings_with_different_sql(execenv)
    # then
    assert run.error is None
    assert sqls_of(run.capture) == [SELECT, UPDATE]
    assert rowcounts_of(run.capture) == [1, 3]


async def test_overlapping_pinned_calls_with_different_params_keep_their_own_rowcount(execenv):
    # when: the first one waits at the driver while the second one reads three rows
    run = await pinned_siblings_with_different_params(execenv)
    # then
    assert run.error is None
    assert [run.capture[0].params, run.capture[1].params] == [FIRST_PARAMS, SECOND_PARAMS]
    assert rowcounts_of(run.capture) == [1, 3]


async def test_overlapping_pinned_execute_and_execute_many_keep_their_own_rowcount(execenv):
    # when: the execute waits at the driver while the execute_many takes three rows
    run = await pinned_siblings_execute_and_execute_many(execenv)
    # then
    assert run.error is None
    assert sqls_of(run.capture) == [INSERT, INSERT]
    assert [run.capture[0].many, run.capture[1].many] == [False, True]
    assert [run.capture[0].params, run.capture[1].params] == [None, None]
    assert rowcounts_of(run.capture) == [1, 3]


async def test_the_captured_time_is_the_query_time_of_the_finished_event(execenv):
    # when
    observed = await observed_alongside()
    # then: a borrowed call waited for its connection, so its total time is longer
    assert observed.run.error is None
    assert observed.finished.queue_time > 0
    assert observed.run.capture[0].time == observed.finished.query_time

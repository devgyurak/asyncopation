"""The delete core (ADR-0013 Decision 5) driven over scripted row counts (no database): the
single-object fast path is one `MarkForRollbackOnError` DELETE with the count kept even at 0; every
other plan runs in one `Atomic(savepoint=False)` with `pre_delete` per instance (pk ascending), the
fast deletes, the field updates and the per-model deletes, each followed by `post_delete` (pk
descending), the signals asked only while a receiver is connected; zero counts are left out of the dict there; the plan and the instances' pks are left
as they were (the entry function resets the pks)."""

from tests.support.deletion.deleting import (
    HUB_2_ANSWERS,
    HUB_2_DELETE_REQUESTS,
    HUB_2_DELETE_REQUESTS_WITH_RECEIVERS,
    drive_delete,
    first_atomic_savepoint,
    instance_pks,
    plan_snapshot,
    planned,
    result_items,
    signal_calls,
    signal_order,
    single_rim_plan,
)
from tests.support.deletion.store import HUB_PK

HUB = HUB_PK + 2


# --------------------------------------------------------------------------- the atomic path
def test_delete_core_runs_a_cascade_in_django_s_order(alias):
    # given
    plan = planned("hub-2", alias)
    # when
    trace = drive_delete(plan, alias, HUB_2_ANSWERS, receivers=True)
    # then
    assert trace.request_names == HUB_2_DELETE_REQUESTS_WITH_RECEIVERS


def test_delete_core_without_receivers_asks_for_no_signal(alias):
    # given
    plan = planned("hub-2", alias)
    # when
    trace = drive_delete(plan, alias, HUB_2_ANSWERS)
    # then
    assert trace.request_names == HUB_2_DELETE_REQUESTS


def test_delete_core_runs_a_cascade_in_one_atomic_block_without_a_savepoint(alias):
    # given
    plan = planned("hub-2", alias)
    # when
    trace = drive_delete(plan, alias, HUB_2_ANSWERS)
    # then
    assert first_atomic_savepoint(trace) is False


def test_delete_core_counts_the_fast_deletes_first_then_each_model(alias):
    # given
    plan = planned("hub-2", alias)
    # when
    trace = drive_delete(plan, alias, HUB_2_ANSWERS)
    # then: field updates are not counted
    assert result_items(trace) == (
        7,
        [("catalog.Rim", 3), ("catalog.Hub", 1), ("catalog.Spoke", 3)],
    )


def test_delete_core_leaves_a_zero_count_out_on_the_atomic_path(alias):
    # given: the rims' fast delete deletes nothing
    plan = planned("hub-2", alias)
    # when
    trace = drive_delete(plan, alias, [0, *HUB_2_ANSWERS[1:]])
    # then
    assert result_items(trace) == (4, [("catalog.Hub", 1), ("catalog.Spoke", 3)])


def test_delete_core_ignores_a_fast_delete_without_a_row_count(alias):
    # given: `_raw_delete` answers None (Django's `execute_sql(ROW_COUNT)` of an empty result)
    plan = planned("hub-2", alias)
    # when
    trace = drive_delete(plan, alias, [None, *HUB_2_ANSWERS[1:]])
    # then
    assert result_items(trace) == (4, [("catalog.Hub", 1), ("catalog.Spoke", 3)])


def test_delete_core_sends_pre_delete_by_ascending_pk_and_post_delete_after_each_model(alias):
    # given
    plan = planned("hub-2", alias)
    # when
    trace = drive_delete(plan, alias, HUB_2_ANSWERS, receivers=True)
    # then
    assert signal_order(trace) == [
        ("pre_delete", "catalog.Hub", HUB),
        ("pre_delete", "catalog.Spoke", 104),
        ("pre_delete", "catalog.Spoke", 105),
        ("pre_delete", "catalog.Spoke", 106),
        ("post_delete", "catalog.Hub", HUB),
        ("post_delete", "catalog.Spoke", 106),
        ("post_delete", "catalog.Spoke", 105),
        ("post_delete", "catalog.Spoke", 104),
    ]


def test_delete_core_sends_instance_using_and_origin_to_every_receiver(alias):
    # given
    plan = planned("hub-2", alias)
    # when
    trace = drive_delete(plan, alias, HUB_2_ANSWERS, receivers=True)
    # then
    first = signal_calls(trace)[0]
    assert first.named == ("instance", "origin", "using")
    assert (first.using, first.origin) == (alias, plan.origin)


def test_delete_core_deletes_a_model_kept_without_instances_with_no_statement(alias):
    # given: composer-1 keeps Track in the data without instances (its tracks are a fast delete)
    plan = planned("composer-1", alias)
    # when: the tracks' fast delete, then the record and the composer
    trace = drive_delete(plan, alias, [3, 1, 1])
    # then
    assert result_items(trace) == (
        5,
        [("deletion_unit.Track", 3), ("deletion_unit.Record", 1), ("deletion_unit.Composer", 1)],
    )
    assert len(trace.statements_on("DELETE")) == 3


def test_delete_core_nulls_a_nullable_cascade_first_when_constraints_cannot_be_deferred(alias):
    # given: the MySQL plan has the Spoke.hub = NULL update first
    plan = planned("hub-2", alias, "mysql")
    # when
    trace = drive_delete(plan, alias, [3, 3, 1, 1, 1, 1, 3])
    # then
    assert trace.executed[1] == (
        'UPDATE "catalog_spoke" SET "hub_id" = %s WHERE "catalog_spoke"."id" IN (%s, %s, %s)',
        (None, 104, 105, 106),
    )


def test_delete_core_does_not_mutate_the_plan(alias):
    # given
    plan = planned("hub-2", alias)
    before = plan_snapshot(plan)
    # when
    drive_delete(plan, alias, HUB_2_ANSWERS)
    # then
    assert plan_snapshot(plan) == before


def test_delete_core_leaves_the_instances_pks_to_the_entry_function(alias):
    # given
    plan = planned("hub-2", alias)
    # when
    drive_delete(plan, alias, HUB_2_ANSWERS)
    # then
    assert instance_pks(plan) == [HUB, 104, 105, 106]


# --------------------------------------------------------------------------- the fast path
def test_delete_core_deletes_a_single_fast_deletable_instance_under_a_rollback_mark(alias):
    # given
    plan = single_rim_plan(alias)
    # when
    trace = drive_delete(plan, alias, [1])
    # then: no transaction block, no signal
    assert trace.request_names == ["MarkForRollbackOnError", "Compile", "Execute"]
    assert result_items(trace) == (1, [("catalog.Rim", 1)])


def test_delete_core_keeps_a_zero_count_on_the_fast_path(alias):
    # given
    plan = single_rim_plan(alias)
    # when
    trace = drive_delete(plan, alias, [0])
    # then
    assert result_items(trace) == (0, [("catalog.Rim", 0)])


def test_delete_core_takes_the_atomic_path_for_a_single_instance_with_receivers(alias):
    # given
    plan = single_rim_plan(alias)
    # when
    trace = drive_delete(plan, alias, [1], receivers=True)
    # then
    assert trace.request_names == [
        "Atomic",
        "SendSignal",
        "Compile",
        "Execute",
        "SendSignal",
    ]
    assert result_items(trace) == (1, [("catalog.Rim", 1)])


def test_delete_core_deletes_each_model_s_pks_in_reverse(alias):
    # given
    plan = planned("hub-2", alias)
    # when
    trace = drive_delete(plan, alias, HUB_2_ANSWERS)
    # then: Collector.delete reverses every instance list before its delete_batch
    assert trace.executed[-1] == (
        'DELETE FROM "catalog_spoke" WHERE "catalog_spoke"."id" IN (%s, %s, %s)',
        (106, 105, 104),
    )

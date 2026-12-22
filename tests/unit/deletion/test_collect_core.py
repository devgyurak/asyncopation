"""The collect core (ADR-0013 Decision 4) beside Django's own `Collector.collect` over the same
in-memory rows (no database): the same `Evaluate` / `BatchSize` requests in the same order, the
same plan (data in delete order, fast deletes, field updates, dependencies), the same
`ProtectedError` / `RestrictedError`, under PostgreSQL's and MySQL's answers, a batch size that
splits the objects and connected model-signal receivers. Then the refusals of Decisions 6 and 9:
`NotImplementedError` before any write, and for an unsupported handler even when no row references
the deleted objects."""

import pytest

from harness.catalog.models import Hub, Spoke
from tests.support.deletion.deleting import instance_pks
from tests.support.deletion.models import FromDbOverride, InitOverride
from tests.support.deletion.scripted import (
    COLLECT_CASE_NAMES,
    FAST_DELETED,
    PLANNED_CASE_NAMES,
    REFUSED_BY_DJANGO,
    VARIANT_NAMES,
    can_defer,
    collected_with_post_init,
    collector_view,
    django_collect,
    evaluate_deferrals,
    evaluated_attnames,
    expected_trace,
    fast_delete_labels,
    field_update_values,
    instances_in_pk_order,
    later_evaluate_fetch_modes,
    missing_words,
    our_collect,
    plan_view,
)
from tests.support.deletion.store import HUB_PK

HUB_2_COLLECT_REQUESTS = [
    ("Evaluate", "catalog.Hub"),
    ("BatchSize", ("hub",), 1),  # Spoke.hub (CASCADE)
    ("Evaluate", "catalog.Spoke"),
    ("BatchSize", ("spoke",), 3),  # the spokes' rims: a fast delete (after the spokes' loop)
    ("BatchSize", ("hub",), 1),  # Guard.hub (PROTECT)
    ("Evaluate", "catalog.Guard"),
    ("BatchSize", ("nulled",), 1),  # SET_NULL: lazy, never evaluated
    ("BatchSize", ("defaulted",), 1),  # SET_DEFAULT
    ("Evaluate", "catalog.Fallback"),
    ("BatchSize", ("set_to",), 1),  # SET(value): lazy, never evaluated
]  # Loose.hub (DO_NOTHING) asks nothing


# --------------------------------------------------------------------------- against Django
@pytest.mark.parametrize("variant", VARIANT_NAMES)
@pytest.mark.parametrize("case", COLLECT_CASE_NAMES)
def test_collect_core_makes_django_s_requests_in_django_s_order(alias, case, variant):
    # given
    django = django_collect(case, alias, variant)
    # when
    ours = our_collect(case, alias, variant)
    # then: the same requests, aliases included; the rows of a PROTECT / RESTRICT relation are
    # loaded whole (ADR-0013 Decision 10, `expected_trace`)
    assert ours.trace == expected_trace(django.trace)


@pytest.mark.parametrize("variant", VARIANT_NAMES)
@pytest.mark.parametrize("case", PLANNED_CASE_NAMES)
def test_collect_core_plans_what_django_s_collector_deletes(alias, case, variant):
    # given
    django = django_collect(case, alias, variant)
    # when
    ours = our_collect(case, alias, variant)
    # then
    assert (ours.error, django.error) == (None, None)
    assert plan_view(ours.plan) == collector_view(django.collector)


@pytest.mark.parametrize("variant", VARIANT_NAMES)
@pytest.mark.parametrize("case", REFUSED_BY_DJANGO)
def test_collect_core_raises_django_s_error_with_its_message_and_objects(alias, case, variant):
    # given
    django = django_collect(case, alias, variant)
    # when
    ours = our_collect(case, alias, variant)
    # then
    assert django.error_view is not None
    assert ours.error_view == django.error_view


# --------------------------------------------------------------------------- readable pins
def test_collect_core_of_a_hub_asks_for_each_relation_in_turn(alias):
    # when
    run = our_collect("hub-2", alias)
    # then
    assert run.brief == HUB_2_COLLECT_REQUESTS


@pytest.mark.parametrize("case", FAST_DELETED)
def test_collect_core_of_a_fast_deletable_queryset_makes_no_request(alias, case):
    # when
    run = our_collect(case, alias)
    # then
    assert run.requests == []
    assert (run.plan.data, len(run.plan.fast_deletes)) == ((), 1)


def test_collect_core_with_receivers_evaluates_a_queryset_django_would_fast_delete(alias):
    # when
    run = our_collect("rims", alias, "with-receivers")
    # then
    assert run.brief == [("Evaluate", "catalog.Rim")]
    assert run.plan.fast_deletes == ()


def test_collect_core_never_evaluates_a_set_null_or_set_value_relation(alias):
    # when
    run = our_collect("hub-2", alias)
    # then: only SET_DEFAULT's relation is read
    assert evaluated_attnames(run, "catalog.Fallback") == {"defaulted_id"}


def test_collect_core_splits_the_objects_at_the_batch_size(alias):
    # when: four hubs, two per batch
    run = our_collect("hubs-2-to-5", alias, "batch-of-2")
    # then
    assert run.brief.count(("Evaluate", "catalog.Spoke")) == 2


def test_collect_core_splits_a_fast_delete_at_the_batch_size(alias):
    # when: hub-5's five spokes, two per batch
    run = our_collect("hub-5", alias, "batch-of-2")
    # then
    assert fast_delete_labels(run) == ["catalog.Rim"] * 3


def test_collect_core_gives_every_related_queryset_fetch_raise_peers(alias):
    # when
    run = our_collect("artist-0-restricted", alias)
    # then
    assert later_evaluate_fetch_modes(run) == {"FetchRaisePeers"}


def test_collect_core_protected_error_names_the_protecting_field(alias):
    # when
    run = our_collect("hubs-0-1-protected", alias)
    # then
    assert run.error_view == (
        "ProtectedError",
        "Cannot delete some instances of model 'Hub' because they are referenced through "
        "protected foreign keys: 'Guard.hub'.",
        (("catalog.Guard", 400), ("catalog.Guard", 401), ("catalog.Guard", 402)),
    )


def test_collect_core_refuses_an_artist_whose_album_has_another_artist_s_song(alias):
    # when
    run = our_collect("artist-0-restricted", alias)
    # then: the cross song restricts album-0
    assert run.error_view == (
        "RestrictedError",
        "Cannot delete some instances of model 'Artist' because they are referenced through "
        "restricted foreign keys: 'Song.album'.",
        (("catalog.Song", 730),),
    )


def test_collect_core_resolves_the_restrict_diamond_through_a_fast_deleted_cascade(alias):
    # when: nothing references a track, so the composer's tracks are a fast delete
    run = our_collect("composer-1", alias)
    # then: Track stays in the data without instances, first
    assert plan_view(run.plan).data == (
        ("deletion_unit.Track", ()),
        ("deletion_unit.Record", (1,)),
        ("deletion_unit.Composer", (1,)),
    )
    assert fast_delete_labels(run) == ["deletion_unit.Track"]


def test_collect_core_records_the_restrict_and_cascade_dependencies(alias):
    # when
    run = our_collect("composer-1", alias)
    # then
    assert plan_view(run.plan).dependencies == {
        "deletion_unit.Composer": frozenset({"deletion_unit.Record"}),
        "deletion_unit.Record": frozenset({"deletion_unit.Track"}),
    }


def test_collect_core_resolves_the_restrict_diamond_through_a_collected_cascade(alias):
    # when: SongNote references a song, so artist-2's songs are collected, not fast-deleted
    run = our_collect("artist-2", alias)
    # then: the songs' notes are the fast delete
    assert plan_view(run.plan).data == (
        ("catalog.Song", (728, 729, 730)),
        ("catalog.Album", (714,)),
        ("catalog.Artist", (702,)),
    )
    assert fast_delete_labels(run) == ["catalog.SongNote"]


def test_collect_core_plans_field_updates_for_set_null_set_default_and_set_value(alias):
    # when
    run = our_collect("hub-2", alias)
    # then: lazy QuerySets for SET_NULL / SET(value), the evaluated objects for SET_DEFAULT
    assert field_update_values(run) == [
        ("catalog.Fallback.nulled", None),
        ("catalog.Fallback.defaulted", -1),
        ("catalog.Fallback.set_to", -2),
    ]
    assert plan_view(run.plan).field_updates[1][3:] == ("catalog.Fallback", (501,))


def test_collect_core_nulls_a_nullable_cascade_first_when_constraints_cannot_be_deferred(alias):
    # when: MySQL / MariaDB
    run = our_collect("hub-2", alias, "mysql")
    # then
    assert plan_view(run.plan).field_updates[0] == (
        "catalog.Spoke.hub",
        None,
        None,
        "catalog.Spoke",
        (104, 105, 106),
    )


def test_collect_core_does_not_null_a_cascade_when_constraints_can_be_deferred(alias):
    # when: PostgreSQL
    run = our_collect("hub-2", alias)
    # then
    assert plan_view(run.plan).field_updates[0][0] == "catalog.Fallback.nulled"


@pytest.mark.parametrize("case", PLANNED_CASE_NAMES)
def test_collect_core_lists_each_model_s_instances_by_ascending_pk(alias, case):
    # when
    run = our_collect(case, alias)
    # then
    assert instances_in_pk_order(run.plan) is True


def test_collect_core_plan_keeps_the_alias_and_the_origin(alias):
    # when
    run = our_collect("hub-2", alias)
    # then
    assert run.plan.using == alias
    assert run.plan.origin is run.origin


def test_collect_core_plan_holds_the_instances_it_evaluated(alias):
    # when
    run = our_collect("hub-2", alias)
    # then
    assert instance_pks(run.plan) == [HUB_PK + 2, 104, 105, 106]


# --------------------------------------------------------------------------- refusals
@pytest.mark.parametrize(
    ("case", "words"),
    [
        pytest.param("set-callable", ("#22", "ByCallable", "target"), id="set-callable"),
        pytest.param("custom-handler", ("#22", "ByCustom", "target"), id="custom-handler"),
        pytest.param("set-look-alike", ("#22", "ByLookalike", "target"), id="set-look-alike"),
        pytest.param("mti-child", ("#22", "Kiosk"), id="mti-child"),
        pytest.param("mti-child-by-cascade", ("#22", "Kiosk"), id="mti-child-by-cascade"),
        pytest.param("generic-relation", ("#22", "Book"), id="generic-relation"),
        pytest.param(
            "raw-delete-fast-related",
            ("#22", "RawDeleteQuerySet", "deletion_unit.Crate", "_raw_delete()", "call delete()"),
            id="raw-delete-fast-related",
        ),
        pytest.param(
            "raw-delete-root",
            ("#22", "RawDeleteQuerySet", "deletion_unit.Crate", "_raw_delete()", "call delete()"),
            id="raw-delete-root",
        ),
        # the QuerySet class only inherits the override (third review t7)
        pytest.param(
            "inherited-raw-delete-fast-related",
            ("#22", "InheritedRawDeleteQuerySet", "deletion_unit.Bale", "_raw_delete()"),
            id="inherited-raw-delete-fast-related",
        ),
        pytest.param(
            "inherited-raw-delete-root",
            ("#22", "InheritedRawDeleteQuerySet", "deletion_unit.Bale", "_raw_delete()"),
            id="inherited-raw-delete-root",
        ),
        pytest.param(
            "update-set-null",
            ("#22", " UpdatingQuerySet", "deletion_unit.Buoy", "pier", "update()", "call delete()"),
            id="update-set-null",
        ),
        # Django would raise the anchor's ProtectedError and never call update()
        pytest.param(
            "update-beside-protect",
            (" UpdatingQuerySet", "deletion_unit.Float", "pontoon", "update()"),
            id="update-beside-protect",
        ),
        pytest.param(
            "inherited-update-set-value",
            ("#22", "InheritedUpdatingQuerySet", "deletion_unit.Bollard", "quay", "update()"),
            id="inherited-update-set-value",
        ),
    ],
)
def test_collect_core_refuses_an_unsupported_relation_or_model(alias, case, words):
    # when
    run = our_collect(case, alias)
    # then
    assert type(run.error) is NotImplementedError
    assert missing_words(run.error, words) == []


@pytest.mark.parametrize(
    ("case", "label"),
    [
        pytest.param("set-callable", "deletion_unit.Target", id="set-callable"),
        pytest.param("custom-handler", "deletion_unit.CustomTarget", id="custom-handler"),
        pytest.param("set-look-alike", "deletion_unit.LookalikeTarget", id="set-look-alike"),
    ],
)
def test_collect_core_refuses_a_handler_before_reading_its_rows_even_when_there_are_none(
    alias, case, label
):
    # when: no row references the target
    run = our_collect(case, alias)
    # then: no BatchSize, no Evaluate of the related model
    assert run.brief == [("Evaluate", label)]
    assert type(run.error) is NotImplementedError


def test_collect_core_refuses_an_mti_child_before_reading_its_parent(alias):
    # when
    run = our_collect("mti-child", alias)
    # then
    assert run.brief == [("Evaluate", "catalog.Kiosk")]
    assert type(run.error) is NotImplementedError


@pytest.mark.parametrize(
    ("case", "requests"),
    [
        # the dock is read and its crates batched; the crates' QuerySet is never evaluated
        pytest.param(
            "raw-delete-fast-related",
            [("Evaluate", "deletion_unit.Dock"), ("BatchSize", ("dock",), 1)],
            id="raw-delete-fast-related",
        ),
        pytest.param("raw-delete-root", [], id="raw-delete-root"),
        pytest.param(
            "inherited-raw-delete-fast-related",
            [("Evaluate", "deletion_unit.Wharf"), ("BatchSize", ("wharf",), 1)],
            id="inherited-raw-delete-fast-related",
        ),
        pytest.param("inherited-raw-delete-root", [], id="inherited-raw-delete-root"),
    ],
)
def test_collect_core_refuses_a_fast_delete_whose_queryset_overrides_raw_delete_without_a_plan(
    alias, case, requests
):
    # when: Django's Collector.delete would call the class's _raw_delete() for this fast delete
    run = our_collect(case, alias)
    # then: refused while collecting (only reads were asked for), so the delete core never runs
    assert type(run.error) is NotImplementedError
    assert run.brief == requests
    assert run.plan is None


@pytest.mark.parametrize(
    ("case", "requests"),
    [
        pytest.param(
            "update-set-null",
            [("Evaluate", "deletion_unit.Pier"), ("BatchSize", ("pier",), 1)],
            id="update-set-null",
        ),
        pytest.param(
            "inherited-update-set-value",
            [("Evaluate", "deletion_unit.Quay"), ("BatchSize", ("quay",), 1)],
            id="inherited-update-set-value",
        ),
    ],
)
def test_collect_core_refuses_a_lazy_update_whose_queryset_overrides_update_without_a_plan(
    alias, case, requests
):
    # when: Django's Collector.delete would call the class's update() for this relation
    run = our_collect(case, alias)
    # then: refused while collecting, so the delete core never runs
    assert type(run.error) is NotImplementedError
    assert run.brief == requests
    assert run.plan is None


def test_collect_core_keeps_an_update_override_django_does_not_call(alias):
    # when: MySQL, where a nullable CASCADE is set to NULL before the delete
    run = our_collect("jetty-1", alias, "mysql")
    # then: both updates come from evaluated instances (`update_batch`)
    assert run.error is None
    assert set(plan_view(run.plan).field_updates) == {
        ("deletion_unit.Cleat.jetty", None, None, "deletion_unit.Cleat", (1,)),
        ("deletion_unit.Skiff.jetty", None, None, "deletion_unit.Skiff", (1,)),
    }


def test_collect_core_collects_a_market_without_kiosks(alias):
    # when: collect never reaches a kiosk instance
    run = our_collect("market-without-kiosks", alias)
    # then
    assert run.error is None
    assert plan_view(run.plan).data == (("catalog.Market", (802,)),)


# --------------------------------------------------------------------------- review additions
def test_collect_core_gathers_protected_objects_across_batches(alias):
    # when: one hub per batch; guards protect hub-0 and hub-1 (two batches)
    run = our_collect("hubs-0-1-protected", alias, "batch-of-1")
    # then
    assert run.brief.count(("Evaluate", "catalog.Guard")) == 3
    assert run.error_objects == (
        ("catalog.Guard", 400),
        ("catalog.Guard", 401),
        ("catalog.Guard", 402),
    )


def test_collect_core_keeps_the_data_order_when_sort_cannot_progress(alias):
    # when: Node depends on itself (a non-nullable self cascade) and on Leaf (collected because
    # receivers are connected): sort() places Leaf, then finds no progress and returns early
    run = our_collect("self-dependent", alias, "with-receivers")
    # then: the insertion order, not Leaf first
    assert plan_view(run.plan).data == (
        ("deletion_unit.Node", (2, 3)),
        ("deletion_unit.Leaf", (1,)),
    )
    assert plan_view(run.plan).dependencies == {
        "deletion_unit.Node": frozenset({"deletion_unit.Node", "deletion_unit.Leaf"}),
    }


def test_collect_core_loads_every_field_of_a_model_with_post_init_receivers(alias):
    # when: Spoke has a post_init receiver, which could read a deferred field
    ours = collected_with_post_init("hub-2", alias, Spoke, "ours")
    # then: no only() (Django defers and would load a read field with one query per instance)
    assert evaluate_deferrals(ours, "catalog.Spoke") == {((), True)}


def test_django_defers_the_fields_of_a_model_with_post_init_receivers(alias):
    # when
    django = collected_with_post_init("hub-2", alias, Spoke, "django")
    # then: the divergence the test above pins
    assert evaluate_deferrals(django, "catalog.Spoke") == {(("id",), False)}


@pytest.mark.parametrize(
    ("model", "post_init", "expected"),
    [
        pytest.param(Hub, False, True, id="plain-model"),
        pytest.param(Hub, True, False, id="post-init-receiver"),
        pytest.param(InitOverride, False, False, id="init-override"),
        pytest.param(FromDbOverride, False, False, id="from-db-override"),
    ],
)
def test_can_defer_only_when_building_an_instance_reads_no_field(model, post_init, expected):
    # when
    deferrable = can_defer(model, post_init=post_init)
    # then
    assert deferrable is expected

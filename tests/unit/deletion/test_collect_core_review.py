"""The collect core (ADR-0013 Decision 4) on the cases the #94 review found untested, beside
Django's `Collector.collect` over the same in-memory rows where Django is the oracle (the
comparisons of `test_collect_core.py` run every case below too): PROTECT reached through a CASCADE
(the nested `ProtectedError` re-keyed by the outer relation, two protecting relations in one
message), a base manager with `prefetch_related` lookups, the rows of a PROTECT / RESTRICT relation
loaded whole (they are the error's objects), the alias of every evaluated QuerySet, a FK with
`to_field`, a proxy model and SET_DEFAULT with a callable default."""

import pytest

from harness.catalog.models import HUB_FALLBACK_SET
from tests.support.deletion.scripted import (
    WHOLE,
    collected_with_default,
    collector_view,
    django_collect,
    evaluate_deferrals,
    evaluate_wheres,
    evaluated_aliases,
    evaluated_prefetch_lookups,
    field_update_values,
    our_collect,
    plan_view,
    protect_or_restrict_deferrals,
)


# --------------------------------------------------------------------------- PROTECT through CASCADE
def test_collect_core_rekeys_a_protected_error_raised_through_a_cascade(alias):
    # when: root-3's branch is pinned (Pin.branch is PROTECT, Branch.root is CASCADE)
    run = our_collect("root-pinned-through-cascade", alias)
    # then: Django's outer message names the cascading relation, not the protecting one
    assert run.error_view == (
        "ProtectedError",
        "Cannot delete some instances of model 'Root' because they are referenced through "
        "protected foreign keys: 'Branch.root'.",
        (("deletion_unit.Pin", 3),),
    )


def test_collect_core_names_a_cascade_and_a_direct_protect_in_one_message(alias):
    # when: root-1's branches are pinned and clamped, and root-1 is staked
    run = our_collect("root-two-protecting-relations", alias)
    # then
    assert run.error_view == (
        "ProtectedError",
        "Cannot delete some instances of model 'Root' because they are referenced through "
        "protected foreign keys: 'Branch.root', 'Stake.root'.",
        (
            ("deletion_unit.Clamp", 1),
            ("deletion_unit.Pin", 1),
            ("deletion_unit.Pin", 2),
            ("deletion_unit.Stake", 1),
        ),
    )


def test_collect_core_names_both_protecting_relations_of_a_model(alias):
    # when
    run = our_collect("branches-pinned-and-clamped", alias)
    # then
    assert run.error_view == (
        "ProtectedError",
        "Cannot delete some instances of model 'Branch' because they are referenced through "
        "protected foreign keys: 'Pin.branch', 'Clamp.branch'.",
        (("deletion_unit.Clamp", 1), ("deletion_unit.Pin", 1), ("deletion_unit.Pin", 2)),
    )


@pytest.mark.parametrize("case", ["root-pinned-through-cascade", "root-two-protecting-relations"])
def test_collect_core_raises_django_s_error_for_a_protect_through_a_cascade(alias, case):
    # given
    django = django_collect(case, alias)
    # when
    ours = our_collect(case, alias)
    # then
    assert django.error_view is not None
    assert ours.error_view == django.error_view


def test_collect_core_cascades_into_unprotected_branches(alias):
    # when
    run = our_collect("root-unprotected", alias)
    # then
    assert run.error is None
    assert plan_view(run.plan).data == (
        ("deletion_unit.Branch", (3,)),
        ("deletion_unit.Root", (2,)),
    )


# --------------------------------------------------------------------------- base manager prefetch
def test_collect_core_drops_the_prefetch_lookups_of_a_base_manager(alias):
    # when: Bin._base_manager adds prefetch_related("shelf")
    run = our_collect("shelf-1", alias)
    # then: no hidden prefetch query, no refusal
    assert run.error is None
    assert evaluated_prefetch_lookups(run, "deletion_unit.Bin") == {()}


def test_collect_core_plans_a_shelf_as_django_does(alias):
    # given
    django = django_collect("shelf-1", alias)
    # when
    ours = our_collect("shelf-1", alias)
    # then
    assert ours.error is None
    assert plan_view(ours.plan) == collector_view(django.collector)


# --------------------------------------------------------------------------- whole error objects
@pytest.mark.parametrize(
    ("case", "label"),
    [
        pytest.param("hub-2", "catalog.Guard", id="protect"),
        pytest.param("album-0-restricted", "catalog.Song", id="restrict"),
        pytest.param("artist-1", "catalog.Song", id="restrict-and-its-check"),
        pytest.param("root-pinned-through-cascade", "deletion_unit.Pin", id="protect-in-cascade"),
        pytest.param("gate-latched", "deletion_unit.Latch", id="restrict-referenced"),
    ],
)
def test_collect_core_loads_the_rows_of_a_protect_or_restrict_relation_whole(alias, case, label):
    # when
    run = our_collect(case, alias)
    # then: they become the error's objects, which the caller reads after the error (a CASCADE
    # evaluation of the same model, artist-1's songs, stays deferred as Django's)
    assert protect_or_restrict_deferrals(run, label) == {WHOLE}


@pytest.mark.parametrize(
    ("case", "label"),
    [
        pytest.param("root-pinned-through-cascade", "deletion_unit.Pin", id="protect"),
        pytest.param("gate-latched", "deletion_unit.Latch", id="restrict"),
    ],
)
def test_django_defers_the_rows_of_a_protect_or_restrict_relation_that_is_referenced(
    alias, case, label
):
    # when: Pin is referenced by PinNote, Latch by LatchNote, so Django keeps only their `id`
    django = django_collect(case, alias)
    # then: the divergence the test above pins (Django loads a deferred field lazily)
    assert evaluate_deferrals(django, label) == {(("id",), False)}


def test_collect_core_raises_django_s_restricted_error_for_a_referenced_restrict_child(alias):
    # when: gate-1's latch (Latch.gate is RESTRICT) is collected by nothing else
    run = our_collect("gate-latched", alias)
    # then
    assert run.error_view == (
        "RestrictedError",
        "Cannot delete some instances of model 'Gate' because they are referenced through "
        "restricted foreign keys: 'Latch.gate'.",
        (("deletion_unit.Latch", 1),),
    )


# --------------------------------------------------------------------------- the alias
@pytest.mark.parametrize("case", ["hub-2", "artist-1", "owner-a", "shelf-1"])
def test_collect_core_evaluates_every_queryset_on_the_deletion_s_alias(alias, case):
    # when
    run = our_collect(case, alias)
    # then: `related_objects` keeps `.using(alias)` (the router would answer `default`)
    assert evaluated_aliases(run) == {alias}


# --------------------------------------------------------------------------- to_field and proxy
def test_collect_core_filters_a_to_field_relation_by_the_target_field(alias):
    # when: Ticket.owner has to_field="code"
    run = our_collect("owner-a", alias)
    # then
    assert evaluate_wheres(run, "deletion_unit.Ticket") == {
        ("AND", False, (("owner_id", "in", ("a",)),))
    }
    assert plan_view(run.plan).data == (
        ("deletion_unit.Ticket", (1, 2)),
        ("deletion_unit.Owner", (1,)),
    )


def test_collect_core_keys_a_proxy_s_dependencies_by_its_concrete_model(alias):
    # when: a proxy is deleted; with receivers its badges (FK to the proxy) are collected too
    run = our_collect("owner-proxy-a", alias, "with-receivers")
    # then: data under the proxy, dependencies under the concrete model
    assert plan_view(run.plan).dependencies == {
        "deletion_unit.Owner": frozenset({"deletion_unit.Badge", "deletion_unit.Ticket"}),
        "deletion_unit.Ticket": frozenset({"deletion_unit.Stub"}),
    }


def test_collect_core_sorts_a_proxy_after_its_concrete_model_s_dependencies(alias):
    # when
    run = our_collect("owner-proxy-a", alias, "with-receivers")
    # then
    assert plan_view(run.plan).data == (
        ("deletion_unit.Stub", (1,)),
        ("deletion_unit.Badge", (1,)),
        ("deletion_unit.Ticket", (1, 2)),
        ("deletion_unit.OwnerProxy", (1,)),
    )


@pytest.mark.parametrize("variant", ["postgresql", "with-receivers"])
@pytest.mark.parametrize("case", ["owner-a", "owner-proxy-a", "owners"])
def test_collect_core_plans_to_field_and_proxy_deletes_as_django_does(alias, case, variant):
    # given
    django = django_collect(case, alias, variant)
    # when
    ours = our_collect(case, alias, variant)
    # then
    assert ours.error is None
    assert plan_view(ours.plan) == collector_view(django.collector)


# --------------------------------------------------------------------------- SET_DEFAULT
def test_collect_core_plans_set_default_with_the_value_of_a_callable_default(alias):
    # when: Fallback.defaulted's default is `lambda: HUB_FALLBACK_SET` (not its static -1)
    run = collected_with_default("hub-2", alias, HUB_FALLBACK_SET, "ours")
    # then: the called value, not the callable
    assert field_update_values(run)[1] == ("catalog.Fallback.defaulted", HUB_FALLBACK_SET)


def test_collect_core_plans_a_callable_set_default_as_django_does(alias):
    # given
    django = collected_with_default("hub-2", alias, HUB_FALLBACK_SET, "django")
    # when
    ours = collected_with_default("hub-2", alias, HUB_FALLBACK_SET, "ours")
    # then
    assert plan_view(ours.plan) == collector_view(django.collector)

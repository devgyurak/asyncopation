"""The collect of one instance and the parents of multi-table inheritance children (ADR-0013 Decisions
1 and 9), beside Django's `Collector` over the same in-memory rows."""

import pytest

from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from harness.catalog.models import DbHub
from tests.support.deletion.instances import (
    INSTANCE_NAMES,
    aliases_of,
    aliases_used,
    book_without_a_content_type_row,
    collected_labels,
    content_type_key,
    fast_deleted_labels,
    ferries_without_a_parent_row,
    ferry_with_a_cached_parent,
    fields_read,
    generic_targets_view,
    instance_views,
    is_ported,
    kept_parent_requests,
    origin_is_the_instance,
    parent_keys_by_code,
    parents_the_children_hold,
    refusal,
    requests_of_an_instance,
    routed_alias,
    unsaved_in_django,
)
from tests.support.deletion.models import Ferry, Owner, Raft
from tests.support.deletion.scripted import our_collect


@pytest.mark.parametrize("name", INSTANCE_NAMES)
def test_an_instance_is_collected_as_django_s_model_delete_collects_it(alias, name):
    # when
    django, ours = instance_views(name, alias)
    # then
    assert ours == django


@pytest.mark.parametrize(
    ("name", "labels"),
    [
        pytest.param("ferry", ["Ferry", "Vessel"], id="with-its-parent"),
        pytest.param("ferry-keep-parents", ["Ferry"], id="keep-parents"),
        pytest.param("hovercraft", ["Engine", "Hovercraft", "Vessel"], id="with-two-parents"),
        pytest.param("racer", ["Engine", "Hovercraft", "Racer", "Vessel"], id="a-grandchild"),
        pytest.param("barge-keep-parents", ["Barge"], id="keep-parents-behind-an-own-pk"),
    ],
)
def test_the_rows_of_an_instance_are_those_of_its_tables_and_relations(alias, name, labels):
    # when
    collected = collected_labels(name, alias)
    # then
    assert sorted(collected) == labels


def test_every_generic_relation_of_a_model_is_followed(alias):
    # when
    loaded, deleted_at_once = collected_labels("topic", alias), fast_deleted_labels("topic", alias)
    # then: the stamps restrict the remarks, which is no error because they go too
    assert (sorted(loaded), deleted_at_once) == (["Remark", "Stamp", "Topic"], ["Stamp"])


def test_the_deferred_parents_of_a_batch_are_loaded_with_one_query(alias):
    # when: the ferries defer their parents' fields, the barges the link to the parent as well
    run = our_collect("harbor", alias)
    # then: Django runs one query per child and field
    assert run.error is None
    assert run.brief == [
        ("Evaluate", "deletion_unit.Harbor"),
        ("BatchSize", ("harbor",), 1),
        ("Evaluate", "deletion_unit.Ferry"),
        ("BatchSize", ("id",), 2),
        ("Evaluate", "deletion_unit.Vessel"),
        ("BatchSize", ("ferry",), 2),
        ("BatchSize", ("harbor",), 1),
        ("Evaluate", "deletion_unit.Barge"),
        ("BatchSize", ("number",), 2),
        ("Evaluate", "deletion_unit.Barge"),
        ("BatchSize", ("id",), 2),
        ("Evaluate", "deletion_unit.Vessel"),
        ("BatchSize", ("barge",), 2),
    ]


def test_whole_children_build_their_parents_without_a_query(alias):
    # when
    run = our_collect("kiosks", alias)
    # then
    assert run.brief == [("Evaluate", "catalog.Kiosk")]


@pytest.mark.parametrize(
    ("name", "first"),
    [
        pytest.param(
            "owner-deferring-a-target",
            [("BatchSize", ("id",), 1), ("Evaluate", "deletion_unit.Owner")],
            id="the-target-of-a-relation",
        ),
        pytest.param(
            "barge-deferring-its-link",
            [("BatchSize", ("number",), 1), ("Evaluate", "deletion_unit.Barge")],
            id="the-link-to-the-parent",
        ),
    ],
)
def test_a_field_the_instance_defers_is_loaded_before_it_is_read(alias, name, first):
    # when
    requests = requests_of_an_instance(name, alias)
    # then
    assert requests[:2] == first


def test_a_cached_parent_is_deleted_as_it_is(alias):
    # when
    is_the_cached_one, requests = ferry_with_a_cached_parent(alias)
    # then: the ferry's trips are the only request, no parent row is read
    assert is_the_cached_one is True
    assert requests == [("BatchSize", ("ferry",), 1)]


def test_a_child_whose_parent_row_is_gone_raises_does_not_exist(alias):
    # when
    missing, complete = ferries_without_a_parent_row(alias)
    # then: as the query Django runs for that child, and nothing more is collected
    assert type(missing.error).__name__ == "DoesNotExist"
    assert str(missing.error) == "Vessel matching query does not exist."
    assert missing.trace == complete.trace[: len(missing.trace)]
    assert missing.brief[-1] == ("Evaluate", "deletion_unit.Vessel")


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        pytest.param("harbor", {FETCH_RAISE_PEERS}, id="loaded"),
        pytest.param("kiosks", set(), id="built"),
    ],
)
def test_a_child_holds_the_parent_that_is_deleted(alias, case, expected):
    # when: the parents are loaded, or built from the children's columns
    held, modes = parents_the_children_hold(case, alias)
    # then: a receiver reads the parent without a query, and no lazy load is possible from it
    assert held is True
    assert modes == expected


def test_the_parents_are_read_on_the_alias_of_the_delete(alias):
    # when
    aliases = aliases_of("harbor", alias)
    # then
    assert aliases == {alias}


def test_the_instance_is_the_origin_of_the_delete(alias):
    # when
    origin = origin_is_the_instance(alias)
    # then
    assert origin is True


@pytest.mark.parametrize(
    ("model", "keep_parents", "fields"),
    [
        pytest.param(Owner, False, {"id", "code"}, id="a-to_field-target"),
        pytest.param(Ferry, False, {"vessel_ptr"}, id="child"),
        pytest.param(Raft, False, {"code"}, id="child-whose-parent-is-referenced"),
        pytest.param(Raft, True, set(), id="child-keeping-its-parent"),
        pytest.param(DbHub, False, set(), id="relations-left-to-the-database"),
    ],
)
def test_only_the_targets_of_followed_relations_are_read(model, keep_parents, fields):
    # when
    read = fields_read(model, keep_parents)
    # then
    assert read == fields


def test_a_kept_parent_s_relations_read_no_field(alias):
    # when: the instance defers the field they refer to
    requests = kept_parent_requests(alias)
    # then
    assert requests == []


def test_parents_are_found_by_the_field_their_children_link_to():
    # when
    keys = parent_keys_by_code()
    # then
    assert keys == ["a", "b"]


# --------------------------------------------------------------------------- generic relations
@pytest.mark.parametrize(
    ("kind", "ported"),
    [("django", True), ("subclass", True), ("subclass-with-its-own", False), ("unrelated", False)],
)
def test_only_django_s_own_bulk_related_objects_is_ported(kind, ported):
    # when
    result = is_ported(kind)
    # then
    assert result is ported


def test_no_generic_relation_is_django_s_without_the_contenttypes_app(monkeypatch):
    # given
    monkeypatch.setattr("asyncopation._django.deletion.is_installed", lambda name: False)
    # when
    result = is_ported("django")
    # then
    assert result is False


@pytest.mark.parametrize(("concrete", "name"), [(True, "owner"), (False, "ownerproxy")])
def test_the_content_type_is_that_of_the_relation_s_model(concrete, name):
    # when
    key = content_type_key(concrete)
    # then
    assert key == ("deletion_unit", name)


def test_the_generic_targets_are_never_lazy(alias):
    # when
    view = generic_targets_view(alias)
    # then
    assert view == (alias, (), True)


def test_a_missing_content_type_row_raises_before_any_write(alias):
    # when
    run = book_without_a_content_type_row(alias)
    # then: Django creates the row
    assert type(run.error).__name__ == "DoesNotExist"
    assert "asyncopation never creates one" in str(run.error)
    assert run.plan is None


# --------------------------------------------------------------------------- before any I/O
@pytest.mark.parametrize(
    ("kind", "error", "words"),
    [
        pytest.param("queryset", "TypeError", "aq(qs).adelete()", id="queryset"),
        pytest.param("class", "TypeError", "one model instance", id="class"),
        pytest.param("own-delete", "NotImplementedError", "overrides delete()", id="own-delete"),
        pytest.param("own-adelete", "NotImplementedError", "not marked", id="own-adelete"),
    ],
)
def test_adelete_of_an_instance_refuses(kind, error, words):
    # when: called, not awaited
    raised = refusal(kind)
    # then
    assert raised[0] == error
    assert words in raised[1]


def test_adelete_of_an_instance_with_its_own_delete_names_the_way_out():
    # when: called, not awaited
    raised = refusal("own-delete")
    # then
    assert "await asyncopation.adelete_base(self" in raised[1]


def test_an_unsaved_instance_is_refused_with_django_s_message():
    # when
    ours, django = refusal("unsaved"), unsaved_in_django()
    # then
    assert django[0] == "ValueError"
    assert ours == django


@pytest.mark.parametrize(
    ("using", "outcome"),
    [(None, ("write", True)), ("other", ("other", False))],
    ids=["router", "using"],
)
def test_an_instance_is_deleted_on_the_write_router_s_alias(using, outcome):
    # when
    routed = routed_alias(using)
    # then
    assert routed == outcome


async def test_using_is_the_alias_of_the_collect_and_of_the_delete():
    # when
    aliases = await aliases_used("other")
    # then
    assert aliases == ("other", "other")

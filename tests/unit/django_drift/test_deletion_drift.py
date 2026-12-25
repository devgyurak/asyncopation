"""Drift: the shape of Django's `on_delete` handlers that `classify_on_delete` relies on (ADR-0013
Decision 6). `SET(...)` returns a new closure per call, recognised by its module, qualified name and
`deconstruct()`; only the non-callable form is lazy; `SKIP_COLLECTION` lists the handlers `collect`
skips. A change here means the classifier may misread a handler. Also the `queryset_only` marker
on `QuerySet.delete` / `adelete` that `Model.aobjects` follows (Decision 1)."""

import pytest

from asyncopation._django.deletion import RecordingCollector
from tests.support.deletion import lookalike
from tests.support.deletion.handlers import deletion, models, parameters_of, queryset_only_marker


def test_set_returns_a_closure_of_django_s_deletion_module():
    # when
    handler = models.SET(1)
    # then
    assert handler.__module__ == "django.db.models.deletion"
    assert handler.__qualname__ == "SET.<locals>.set_on_delete"


def test_set_deconstructs_to_its_path_and_value():
    # when
    handler = models.SET(1)
    # then
    assert handler.deconstruct() == ("django.db.models.SET", (1,), {})


def test_set_of_a_value_is_lazy():
    # when
    handler = models.SET(1)
    # then
    assert handler.lazy_sub_objs is True


def test_set_of_a_callable_is_not_lazy():
    # when
    handler = models.SET(lookalike.sentinel_value)
    # then
    assert hasattr(handler, "lazy_sub_objs") is False


def test_set_null_is_lazy_and_set_default_is_not():
    # when
    lazy = (
        getattr(models.SET_NULL, "lazy_sub_objs", False),
        hasattr(models.SET_DEFAULT, "lazy_sub_objs"),
    )
    # then
    assert lazy == (True, False)


def test_skip_collection_holds_do_nothing_and_the_database_handlers():
    # when
    members = deletion.SKIP_COLLECTION
    # then
    assert members == frozenset(
        {models.DO_NOTHING, models.DB_CASCADE, models.DB_SET_DEFAULT, models.DB_SET_NULL}
    )


@pytest.mark.parametrize("name", ["delete", "adelete"])
def test_django_marks_the_deletes_queryset_only(name):
    # when: `Model.aobjects` refuses them because Django keeps them off managers (ADR-0013)
    marked = queryset_only_marker(name)
    # then
    assert marked is True


@pytest.mark.parametrize(
    "name", ["collect", "add_field_update", "add_restricted_objects", "add_dependency"]
)
def test_the_recorder_of_a_handler_has_the_collector_s_signatures(name):
    # when: `force_collection` is not ported (ADR-0013)
    django = parameters_of(deletion.Collector, name, without="force_collection")
    ours = parameters_of(RecordingCollector, name)
    # then
    assert ours == django

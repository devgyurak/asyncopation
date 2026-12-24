"""The instances of a plain model are built without `Model.__init__`, and are what Django builds;
every model on which the difference could be observed goes through Django (ADR-0017)."""

import pytest

from harness.catalog.models import Book
from tests.support.engine.plain import (
    HOOKED,
    HOOKED_ELSEWHERE,
    LATE,
    PLAIN_QUERIES,
    PlainAuthor,
    inits,
    is_built_without_init,
    observed,
    observed_related,
    raw_states,
)

INSTANCE_CASES = [
    "book_all",
    "book_select_related_author",
    "book_annotated",
    "book_only_title",
    "book_only_author",
    "book_select_related_raise_peers",
    "book_select_related_only",
    "author_select_related_publisher",
    "author_books",
    "category_select_related_grandparent",
    "place_select_related_restaurant",
    "restaurant_all",
    "restaurant_select_related_owner",
]


@pytest.mark.parametrize("name", INSTANCE_CASES)
def test_the_instance_dicts_are_django_s(alias, name):
    # when
    ours, django_s = raw_states(name, alias)
    # then: names, values, their types and their order, on the instance and on its state
    assert ours == django_s


def test_a_plain_model_is_built_without_init():
    # when
    fast = is_built_without_init(PlainAuthor, ["id", "name"])
    # then
    assert fast is True


def test_a_plain_model_with_deferred_fields_is_built_without_init():
    # when
    fast = is_built_without_init(Book, ["id", "title"])
    # then
    assert fast is True


@pytest.mark.parametrize("name", list(PLAIN_QUERIES))
def test_the_materializer_does_not_run_init_for_a_plain_model(alias, name):
    # given
    build, rows = PLAIN_QUERIES[name]
    # when
    calls = inits(build, rows, alias)
    # then
    assert calls == 0


@pytest.mark.parametrize("name", list(HOOKED_ELSEWHERE))
def test_a_model_with_a_hook_on_an_inherited_or_a_relation_field_is_built_by_django(name):
    # given
    model, names = HOOKED_ELSEWHERE[name]
    # when
    fast = is_built_without_init(model, names)
    # then
    assert fast is False


def test_a_row_with_a_field_the_model_does_not_have_goes_through_django():
    # when
    fast = is_built_without_init(PlainAuthor, ["id", "name", "other"])
    # then
    assert fast is False


@pytest.mark.parametrize("hook", list(HOOKED))
def test_a_model_with_a_hook_is_built_by_django(hook):
    # when
    fast = is_built_without_init(HOOKED[hook], ["id", "name"])
    # then
    assert fast is False


@pytest.mark.parametrize("hook", list(HOOKED))
def test_a_hook_sees_what_it_sees_under_django(alias, hook):
    # when
    ours, django_s = observed(HOOKED[hook], alias)
    # then
    assert django_s[0] != []
    assert ours == django_s


@pytest.mark.parametrize("hook", list(HOOKED))
def test_a_hook_of_a_select_related_model_sees_what_it_sees_under_django(alias, hook):
    # when
    ours, django_s = observed_related(HOOKED[hook], alias)
    # then
    assert django_s[0] != []
    assert ours == django_s


@pytest.mark.parametrize("hook", list(LATE))
def test_a_hook_added_after_an_evaluation_is_noticed(alias, hook):
    # given
    observed(PlainAuthor, alias)
    # when
    with LATE[hook]():
        ours, django_s = observed(PlainAuthor, alias)
    # then
    assert django_s[0] != []
    assert ours == django_s


def test_a_model_is_plain_again_once_the_receiver_is_gone(alias):
    # given
    with LATE["post-init-receiver"]():
        observed(PlainAuthor, alias)
    # when
    fast = is_built_without_init(PlainAuthor, ["id", "name"])
    # then
    assert fast is True

"""``manage.py check`` names the overrides that Asyncopation leaves out without an error (ADR-0023 Decision 11)."""

import pytest
from django.core import checks

from asyncopation.apps import check_skipped_iteration
from tests.support.iteration_check import (
    MODELS,
    messages,
    refused_by_a_save,
    reported,
    reported_without_django_s_copies,
)


@pytest.mark.parametrize(
    "name", ["_fetch_all", "_prefetch_related_objects", "__iter__", "aiterator", "__aiter__"]
)
def test_each_method_is_reported(name):
    # when
    found = reported(f"own-{name}")
    # then
    assert found == [f"objects: Own{name} overrides {name}()"]


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("plain-manager", []),
        ("other-methods", []),
        ("inherited", ["objects: Own_fetch_all overrides _fetch_all()"]),
        ("mixin-in-front", ["objects: Mixin overrides __iter__()"]),
        ("mixin-behind", []),
        ("django-s-own-again", []),
        ("back-to-django-s", []),
        ("switched-off", ["objects: Off overrides __iter__()"]),
        ("from-queryset", ["objects: Own_fetch_all overrides _fetch_all()"]),
        ("get-queryset", ["objects: Own_fetch_all overrides _fetch_all()"]),
        (
            "get-queryset-without-from-queryset",
            ["objects: Own_fetch_all overrides _fetch_all()"],
        ),
        ("get-queryset-fails", ["objects: Own_fetch_all overrides _fetch_all()"]),
        ("get-queryset-fails-without-a-class", []),
        ("get-queryset-fails-for-every-name", []),
        ("a-function-makes-the-queryset", ["objects: Own_fetch_all overrides _fetch_all()"]),
        ("get-queryset-of-something-else", []),
        ("second-manager", ["rows: Own_fetch_all overrides _fetch_all()"]),
        ("two-managers-of-a-class", ["objects: Own_fetch_all overrides _fetch_all()"]),
        (
            "two-classes-with-the-same-method",
            ["objects: Own_fetch_all overrides _fetch_all()", "rows: Other overrides _fetch_all()"],
        ),
        ("manager-s-aiterator", ["objects: OwnAiterator overrides aiterator()"]),
        ("without-aobjects", []),
        ("aobjects-taken-away", []),
        ("async-model", ["objects: Own_fetch_all overrides _fetch_all()"]),
        ("proxy", ["rows: Own_fetch_all overrides _fetch_all()"]),
    ],
)
def test_what_is_reported_for_a_model(model, expected):
    # when
    found = reported(model)
    # then
    assert found == expected


def test_a_manager_is_passed_over_when_django_s_copies_cannot_be_told():
    # when
    found = reported_without_django_s_copies("manager-s-aiterator")
    # then
    assert found == []


def test_a_save_takes_a_base_manager_that_from_queryset_did_not_make():
    # when
    refused = refused_by_a_save("get-queryset-without-from-queryset")
    # then
    assert refused is None


def test_the_message_says_what_to_do():
    # when
    (message,) = messages("own-_fetch_all")
    # then
    assert (message.id, message.level) == ("asyncopation.W004", checks.WARNING)
    assert message.obj is MODELS["own-_fetch_all"]
    assert "can give other rows than Django" in message.msg
    assert "SILENCED_SYSTEM_CHECKS = ['asyncopation.W004']" in str(message.hint)


def test_the_check_is_registered_and_finds_nothing_in_the_harness():
    # when
    registered = checks.registry.registry.get_checks()
    # then
    assert check_skipped_iteration in registered
    assert check_skipped_iteration(None) == []

"""What Django's start does with our receiver and system checks (ADR-0026 Decisions 4 and 5)."""

import pytest
from django.core.checks import ERROR, WARNING

from tests.support.auth.processes import (
    AUTH,
    DJANGO_S,
    NEEDS_SETTINGS,
    OURS,
    SUBCLASS,
    TYPES,
    USERS,
    messages,
    models_of_the_import,
    receivers,
)

DJANGO_S_RECEIVER = "django.contrib.auth.models.update_last_login"
OUR_RECEIVER = "asyncopation._django.last_login.update_last_login"
NOTE = "tests.support.auth.notes.apps.note"
OWN = f"{DJANGO_S_RECEIVER} (wrapped)"
NOTES = "tests.support.auth.notes"
DISCONNECTS = "tests.support.auth.disconnects"
REPLACES = "tests.support.auth.replaces"


@pytest.mark.parametrize(
    ("apps", "before", "after"),
    [
        (["asyncopation", TYPES, AUTH, NOTES], [DJANGO_S_RECEIVER, NOTE], [OUR_RECEIVER, NOTE]),
        ([TYPES, AUTH, NOTES, "asyncopation"], [DJANGO_S_RECEIVER, NOTE], [OUR_RECEIVER, NOTE]),
        (["asyncopation", NOTES, TYPES, AUTH], [NOTE, DJANGO_S_RECEIVER], [NOTE, OUR_RECEIVER]),
        ([TYPES, AUTH, DISCONNECTS, NOTES, "asyncopation"], [NOTE], [NOTE]),
        ([TYPES, AUTH, "asyncopation", REPLACES], [OWN], [OWN]),
        (["asyncopation"], [], []),
    ],
    ids=[
        "first",
        "last",
        "behind another app",
        "disconnected",
        "a receiver of the project",
        "no auth app",
    ],
)
def test_our_receiver_takes_the_place_of_django_s(apps, before, after):
    # when
    found = receivers(*apps)
    # then
    assert found == (before, after)


def test_a_user_model_without_last_login_gets_no_receiver():
    # when
    found = receivers("asyncopation", TYPES, AUTH, USERS, user="users.NoLastLogin")
    # then
    assert found == ([], [])


@pytest.mark.parametrize(
    ("user", "backends", "expected"),
    [
        ("Plain", [OURS, DJANGO_S], []),
        ("SavesBoth", [OURS], []),
        ("SavesInSync", [OURS], [("asyncopation.W003", "SavesInSync", WARNING)]),
        ("SavesInSync", [SUBCLASS], [("asyncopation.W003", "SavesInSync", WARNING)]),
        ("SavesInSync", ["my.Backend", OURS], [("asyncopation.W003", "SavesInSync", WARNING)]),
        ("SavesInSync", [DJANGO_S], []),
        ("SavesInSync", [NEEDS_SETTINGS], []),
        (
            "SavesInSync",
            [NEEDS_SETTINGS, SUBCLASS],
            [("asyncopation.W003", "SavesInSync", WARNING)],
        ),
        ("UniqueByConstraint", [OURS], []),
        (
            "NotUnique",
            [OURS],
            [("auth.E003", "NotUnique", ERROR), ("auth.W004", "NotUnique", WARNING)],
        ),
        (
            "NotUnique",
            [OURS, DJANGO_S],
            [("auth.E003", "NotUnique", ERROR), ("auth.W004", "NotUnique", WARNING)],
        ),
        ("NotUnique", [DJANGO_S], [("auth.E003", "NotUnique", ERROR)]),
        ("NotUnique", [SUBCLASS], [("auth.W004", "NotUnique", WARNING)]),
        ("NotUnique", [OURS, "my.Backend"], [("auth.W004", "NotUnique", WARNING)]),
    ],
)
def test_the_checks_of_the_user_model(user, backends, expected):
    # when
    found = messages(user, *backends)
    # then
    assert sorted(found) == expected


def test_checks_of_another_app_say_nothing_about_the_user_model():
    # given
    only_auth = "[__import__('django.apps').apps.apps.get_app_config('auth')]"
    # when
    found = messages("SavesInSync", OURS, configs=only_auth)
    # then
    assert found == []


def test_the_package_imports_no_model():
    # when
    found = models_of_the_import()
    # then
    assert found == []

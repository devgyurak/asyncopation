"""What Django's start does with our receiver and system checks (ADR-0026 Decisions 4 and 5)."""

import pytest
from django.core.checks import ERROR, WARNING

from tests.support.auth.processes import (
    AUTH,
    DJANGO_S,
    OURS,
    TYPES,
    USERS,
    messages,
    models_of_the_import,
    receivers,
)

OUR_RECEIVER = ["asyncopation._django.last_login.update_last_login"]
DISCONNECTS = "tests.support.auth.disconnects"


@pytest.mark.parametrize(
    ("apps", "user", "expected"),
    [
        (["asyncopation", TYPES, AUTH], "auth.User", OUR_RECEIVER),
        ([TYPES, AUTH, "asyncopation"], "auth.User", OUR_RECEIVER),
        ([TYPES, AUTH, DISCONNECTS, "asyncopation"], "auth.User", []),
        ([TYPES, AUTH, "asyncopation", DISCONNECTS], "auth.User", []),
        (["asyncopation", TYPES, AUTH, DISCONNECTS], "auth.User", []),
        (["asyncopation", TYPES, AUTH, USERS], "users.NoLastLogin", []),
        ([TYPES, AUTH, USERS, "asyncopation"], "users.NoLastLogin", []),
        (["asyncopation", TYPES], "auth.User", []),
    ],
    ids=[
        "before auth",
        "after auth",
        "disconnected before us",
        "disconnected after us",
        "disconnected after auth, which was after us",
        "no last_login, before auth",
        "no last_login, after auth",
        "no auth",
    ],
)
def test_our_receiver_takes_the_place_of_django_s(apps, user, expected):
    # when
    found = receivers(*apps, user=user)
    # then
    assert found == expected


@pytest.mark.parametrize(
    ("user", "backends", "expected"),
    [
        ("Plain", [OURS, DJANGO_S], []),
        ("SavesBoth", [OURS], []),
        ("SavesInSync", [OURS], [("asyncopation.W003", "SavesInSync", WARNING)]),
        ("SavesInSync", [DJANGO_S], []),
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

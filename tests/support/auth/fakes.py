"""Users without a database, for the unit tests of the login and the password check."""

from __future__ import annotations

import contextvars
import sys
from typing import Any

from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.hashers import make_password
from django.test import override_settings
from django.utils.functional import SimpleLazyObject
from django.views.debug import ExceptionReporter

from asyncopation._django.last_login import left_to_us, update_last_login
from asyncopation._django.passwords import is_password_of
from tests.support.auth.hashers import HASHES, outdated

HASHERS = override_settings(PASSWORD_HASHERS=["tests.support.auth.hashers.Cheap"])


class User:
    """What Django's receiver and ours use of a user."""

    pk = 1
    last_login: Any = None

    def __init__(self) -> None:
        self.saved: list[Any] = []

    def save(self, *, update_fields: list[str]) -> None:
        self.saved.append(update_fields)


class Hashed:
    """What the check of a password uses of a user, with Django's own method."""

    acheck_password: Any = vars(AbstractBaseUser)["acheck_password"]
    _password: Any = None

    def __init__(self, password: str) -> None:
        self.password = password
        self.saved = 0

    def set_password(self, raw: str) -> None:
        self.password = make_password(raw)
        self._password = raw


class OwnCheck(Hashed):
    async def acheck_password(self, raw: str) -> bool:
        return raw == "of the project"


async def save(user: Any) -> None:
    user.saved += 1


def login_inside(*, times: int = 1, lazy: bool = False) -> tuple[User, list[Any]]:
    user = User()
    with left_to_us() as users:
        for _ in range(times):
            update_last_login(type(user), SimpleLazyObject(lambda: user) if lazy else user)
    return user, users


def login_in_a_task_that_outlived_the_call() -> tuple[User, list[Any]]:
    user = User()
    with left_to_us() as users:
        context = contextvars.copy_context()
    context.run(update_last_login, type(user), user)
    return user, users


def login_outside() -> User:
    user = User()
    update_last_login(type(user), user)
    return user


async def checked(user: Any, password: str) -> tuple[bool, list[str]]:
    """The answer, and where each hash was made."""
    HASHES.clear()
    with HASHERS:
        answer = await is_password_of(user, password, save)
    return answer, list(HASHES)


async def report_of_a_failure(user: Any, password: str) -> str:
    """The error report about a hasher that fails, but only the frames of our files and of asgiref: Django's own
    ``acheck_password()`` shows the password, with or without us."""
    try:
        with HASHERS:
            await is_password_of(user, password, save)
    except ArithmeticError:
        frames = ExceptionReporter(None, *sys.exc_info()).get_traceback_frames()
    else:
        raise AssertionError("the hasher did not fail")
    ours = [f for f in frames if "src/asyncopation" in f["filename"] or "asgiref" in f["filename"]]
    assert ours
    return str([[(name, str(value)) for name, value in frame["vars"]] for frame in ours])


def outdated_user(password: str) -> Hashed:
    return Hashed(outdated(password))

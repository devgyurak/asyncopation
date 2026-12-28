"""Users without a database, for the unit tests of the login and the password check."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import sys
from collections.abc import Awaitable, Callable
from functools import partial
from types import SimpleNamespace
from typing import Any
from unittest import mock

from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.hashers import make_password
from django.test import override_settings
from django.utils.functional import SimpleLazyObject
from django.views.debug import ExceptionReporter

from asyncopation._django.last_login import left_to_us, update_last_login
from asyncopation._django.passwords import is_password_of
from asyncopation.auth.backends import ModelBackend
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


def login_inside(*, lazy: int = 0) -> tuple[User, list[Any]]:
    """``lazy``: in how many lazy objects the user is."""
    user = User()
    given: Any = user
    for _ in range(lazy):
        given = SimpleLazyObject(partial(_same, given))
    with left_to_us(given, "this") as users:
        update_last_login(type(user), given, request="this")
    return user, users


def another_login_inside(*, same_user: bool) -> tuple[User, list[Any]]:
    """A receiver, or a task that was started meanwhile, logs somebody in for another request."""
    first = User()
    user = first if same_user else User()
    with left_to_us(first, "this request") as users:
        update_last_login(type(user), user, request="another request")
    return user, users


def _same(value: Any) -> Any:
    return value


def login_after_the_call(
    *, call: str, same_user: bool, same_request: bool = True
) -> tuple[User, list[Any]]:
    """The receiver runs when the call around it is over: in a task that outlived it, or in the thread of a call that
    was cancelled."""
    first = User()
    kept: list[Any] = []
    with contextlib.suppress(asyncio.CancelledError), left_to_us(first, "this") as left:
        kept += [contextvars.copy_context(), left]
        if call == "cancelled":
            raise asyncio.CancelledError
    user = first if same_user else User()
    context, users = kept
    request = "this" if same_request else "another"
    context.run(partial(update_last_login, type(user), user, request=request))
    return user, users


def two_logins_after_a_cancel() -> list[int]:
    """In a task that outlived a cancelled login: how often the user was saved after its receiver, and after the one of a new
    login of the same user in the same request."""
    user = User()
    kept: list[Any] = []
    with contextlib.suppress(asyncio.CancelledError), left_to_us(user, "this"):
        kept.append(contextvars.copy_context())
        raise asyncio.CancelledError
    receiver = partial(update_last_login, type(user), user, request="this")
    saved = []
    for _ in range(2):
        kept[0].run(receiver)
        saved.append(len(user.saved))
    return saved


def login_after_an_error_behind_the_receiver() -> User:
    """The receiver of the failed login came already, so the next one belongs to a new login."""
    user = User()
    kept: list[Any] = []
    receiver = partial(update_last_login, type(user), user, request="this")
    with contextlib.suppress(LookupError), left_to_us(user, "this"):
        kept.append(contextvars.copy_context())
        receiver()
        raise LookupError
    kept[0].run(receiver)
    return user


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


async def report_of_a_failure(
    call: Callable[[], Awaitable[Any]],
) -> list[tuple[str, dict[str, str]]]:
    """The error report about a hasher that fails: ``(function, variables)`` of the frames of our files and of asgiref.
    Django's own ``acheck_password()`` shows the password, with or without us."""
    try:
        with HASHERS:
            await call()
    except ArithmeticError:
        frames = ExceptionReporter(None, *sys.exc_info()).get_traceback_frames()
    else:
        raise AssertionError("the hasher did not fail")
    return [
        (frame["function"], {name: str(value) for name, value in frame["vars"]})
        for frame in frames
        if "src/asyncopation" in frame["filename"] or "asgiref" in frame["filename"]
    ]


def outdated_user(password: str) -> Hashed:
    return Hashed(outdated(password))


class Manager:
    """The default manager of a user model, with a lookup of its own."""

    def __init__(self, user: Any) -> None:
        self.user = user

    async def aget_by_natural_key(self, username: str) -> Any:
        return self.user


async def report_of_a_login(password: str) -> list[tuple[str, dict[str, str]]]:
    """Through ``aauthenticate()`` of the backend."""
    model: Any = SimpleNamespace(
        USERNAME_FIELD="username",
        _default_manager=Manager(outdated_user(password)),
        DoesNotExist=LookupError,
    )
    with (
        mock.patch("asyncopation.auth.backends.get_user_model", return_value=model),
        mock.patch("asyncopation.auth.backends.refuse_model"),
    ):
        return await report_of_a_failure(
            lambda: ModelBackend().aauthenticate(None, "ann", password)
        )

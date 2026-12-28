"""The calls of an authentication backend through Django's class and through ours (ADR-0026 Validation).

Django's side calls the synchronous method, ours its ``a``-twin. Each side has users of its own, made from the same
data, and records what the call returned or raised, the statements by verb and table, where the hashes were made, and
the row of the user afterwards.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Generator
from dataclasses import dataclass, field
from typing import Any, ClassVar
from unittest import mock

from django.contrib.auth.backends import ModelBackend as DjangoBackend
from django.contrib.auth.base_user import BaseUserManager
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import AnonymousUser, Group, Permission, User
from django.contrib.sessions.models import Session
from django.test import override_settings

from asyncopation import aq, async_atomic
from asyncopation.auth.backends import ModelBackend
from asyncopation.testing import capture_queries
from tests.support.auth.hashers import HASHES, outdated
from tests.support.capture.counts import fresh_capture
from tests.support.deletion.live import statement_shape
from tests.support.seeded import in_sync

ALIAS = "default"
SETTINGS: dict[str, Any] = {"PASSWORD_HASHERS": ["tests.support.auth.hashers.Cheap"]}


def _models_of_users() -> Any:
    models: Any = User
    return models.objects


def _empty() -> None:
    Session.objects.all().delete()
    _models_of_users().all().delete()
    Group.objects.all().delete()


def _permission(codename: str) -> Permission:
    return Permission.objects.get(codename=codename, content_type__app_label="catalog")


def _create() -> None:
    _empty()
    objects = _models_of_users()
    password = make_password("right")
    objects.create(username="ann", password=password)
    objects.create(username="old", password=outdated("right"))
    objects.create(username="off", password=password, is_active=False, is_superuser=True)
    objects.create(username="unusable", password=make_password(None))
    objects.create(username="root", password=password, is_superuser=True)
    member = objects.create(username="member", password=password)
    group = Group.objects.create(name="staff")
    many: Any = group.permissions
    many.add(_permission("change_book"), _permission("view_book"))
    member.groups.add(group)
    member.user_permissions.add(_permission("add_book"), _permission("view_book"))


async def create_users() -> None:
    with override_settings(**SETTINGS):
        await in_sync(_create)


async def delete_users() -> None:
    await in_sync(_empty)


# -- the calls --------------------------------------------------------------------------------------
type Call = tuple[Any, ...]  # the method, then its arguments; `Of(name)` is the user of that name


@dataclass(frozen=True)
class Of:
    username: str


@dataclass(frozen=True)
class PkOf:
    username: str


AUTHENTICATE: dict[str, list[Call]] = {
    "right": [("authenticate", None, "ann", "right")],
    "wrong": [("authenticate", None, "ann", "wrong")],
    "missing user": [("authenticate", None, "nobody", "right")],
    "outdated hash": [("authenticate", None, "old", "right")],
    "outdated hash, twice": [("authenticate", None, "old", "right")] * 2,
    "outdated hash, wrong password": [("authenticate", None, "old", "wrong")],
    "inactive": [("authenticate", None, "off", "right")],
    "unusable password": [("authenticate", None, "unusable", "right")],
    "no name": [("authenticate", None, None, "right")],
    "no password": [("authenticate", None, "ann", None)],
    "get_user": [("get_user", PkOf("ann"))],
    "get_user, inactive": [("get_user", PkOf("off"))],
    "get_user, missing": [("get_user", 0)],
    "get_user, not a key": [("get_user", "x")],
}
PERMISSIONS: dict[str, list[Call]] = {
    f"{method}, {name}": [(method, Of(name), *args)]
    for method, args in [
        ("get_user_permissions", ()),
        ("get_group_permissions", ()),
        ("get_all_permissions", ()),
        ("get_all_permissions", ("an object",)),
        ("has_perm", ("catalog.change_book",)),
        ("has_perm", ("catalog.delete_book",)),
        ("has_module_perms", ("catalog",)),
        ("has_module_perms", ("auth",)),
    ]
    for name in ["ann", "member", "root", "off", "anonymous"]
}
PERMISSIONS["asked twice"] = [
    ("get_all_permissions", Of("member")),
    ("has_perm", Of("member"), "catalog.add_book"),
    ("has_module_perms", Of("member"), "catalog"),
]
CALLS = {**AUTHENTICATE, **PERMISSIONS}


@dataclass
class Side:
    results: list[Any] = field(default_factory=list)
    shapes: list[Any] = field(default_factory=list)
    hashes: int = 0
    on_the_loop: int = 0
    rows: list[Any] = field(default_factory=list)


def written_columns(sql: str) -> list[str]:
    """The columns that an UPDATE sets."""
    if not sql.startswith("UPDATE"):
        return []
    return re.findall(r'[`"](\w+)[`"] = ', sql.partition(" SET ")[2].partition(" WHERE ")[0])


def _shape(sql: str) -> tuple[Any, ...]:
    return *statement_shape(sql), [column.lower() for column in written_columns(sql)]


def _described(result: Any) -> Any:
    return ("user", result.username) if isinstance(result, User) else result


def _row(user: Any) -> tuple[Any, ...]:
    """The number of iterations tells whether the hash is a new one."""
    hashed = user.password.split("$")[:2] if user.has_usable_password() else "unusable"
    return user.username, hashed, user.last_login is not None


def _rows() -> list[Any]:
    return [_row(user) for user in _models_of_users().order_by("username")]


def _users() -> dict[str, Any]:
    return {**{u.username: u for u in _models_of_users().all()}, "anonymous": AnonymousUser()}


def _arguments(call: Call, users: dict[str, Any]) -> list[Any]:
    found = {Of: lambda a: users[a.username], PkOf: lambda a: users[a.username].pk}
    return [found.get(type(arg), lambda a: a)(arg) for arg in call[1:]]


def _finished(side: Side) -> Side:
    side.hashes, side.on_the_loop = len(HASHES), HASHES.count("event loop")
    return side


def _django(calls: list[Call]) -> Side:
    side, backend = Side(), DjangoBackend()
    users = _users()
    HASHES.clear()
    for call in calls:
        with fresh_capture(ALIAS) as queries:
            try:
                result: Any = getattr(backend, call[0])(*_arguments(call, users))
            except Exception as exc:
                result = (type(exc).__name__, str(exc))
        side.results.append(_described(result))
        side.shapes.append([_shape(query["sql"]) for query in queries])
    side.rows = _rows()
    return _finished(side)


async def _ours(calls: list[Call], *, in_block: bool) -> Side:
    side, backend = Side(), ModelBackend()
    users = await in_sync(_users)
    HASHES.clear()

    async def run() -> None:
        for call in calls:
            with capture_queries(ALIAS) as queries:
                try:
                    result: Any = await getattr(backend, f"a{call[0]}")(*_arguments(call, users))
                except Exception as exc:
                    result = (type(exc).__name__, str(exc))
            side.results.append(_described(result))
            side.shapes.append([_shape(query.sql) for query in queries])
        side.rows = [_row(user) for user in await aq(User.objects).order_by("username").alist()]

    if in_block:
        async with async_atomic():
            await run()
    else:
        await run()
    return _finished(side)


async def compare(name: str, *, in_block: bool = False) -> tuple[Side, Side]:
    """(ours, Django's) of the calls ``name``."""
    with override_settings(**SETTINGS):
        await in_sync(_create)
        django_s = await in_sync(lambda: _django(CALLS[name]))
        await in_sync(_create)
        return await _ours(CALLS[name], in_block=in_block), django_s


# -- hooks of a project --------------------------------------------------------------------------------
class ActiveOrNot(ModelBackend):
    def user_can_authenticate(self, user: Any) -> bool:
        return True

    def _get_user_permissions(self, user_obj: Any) -> Any:
        return super()._get_user_permissions(user_obj).filter(codename="add_book")


async def with_hooks() -> tuple[Any, set[str]]:
    backend = ActiveOrNot()
    with override_settings(**SETTINGS):
        inactive = await backend.aauthenticate(None, "off", "right")
        member = await backend.aauthenticate(None, "member", "right")
        return _described(inactive), await backend.aget_user_permissions(member)


class OwnManager(BaseUserManager):
    """The lookup by name is the project's: without regard to case."""

    asked: ClassVar[list[str]] = []

    async def aget_by_natural_key(self, username: str) -> Any:
        self.asked.append(username)
        return await aq(self).aget(username__iexact=username)


class AnyCase(User):
    objects: ClassVar[Any] = OwnManager()

    class Meta:
        proxy = True
        app_label = "auth"


@contextlib.contextmanager
def _user_model(model: Any) -> Generator[None]:
    with (
        override_settings(**SETTINGS),
        mock.patch("asyncopation.auth.backends.get_user_model", return_value=model),
    ):
        yield


async def with_a_natural_key_of_the_project() -> tuple[Any, list[str]]:
    OwnManager.asked.clear()
    with _user_model(AnyCase):
        found = await ModelBackend().aauthenticate(None, "ANN", "right")
    return _described(found), list(OwnManager.asked)


class SavesInSync(User):
    class Meta:
        proxy = True
        app_label = "auth"

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)


async def refused_by_a_backend() -> tuple[str, int]:
    """The error for a user model that ``asave()`` refuses, and how many hashes were made before it."""
    HASHES.clear()
    with _user_model(SavesInSync):
        try:
            await ModelBackend().aauthenticate(None, "ann", "right")
        except NotImplementedError as exc:
            return str(exc), len(HASHES)
    return "", len(HASHES)

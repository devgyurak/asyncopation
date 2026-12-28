"""Views with logins (ADR-0026), and one login through each of the ways that a project has."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any
from unittest import mock

from django.contrib import auth
from django.contrib.auth.models import AnonymousUser, User
from django.contrib.auth.signals import user_logged_in
from django.contrib.sessions.backends.db import SessionStore as DjangoStore
from django.contrib.sessions.models import Session
from django.http import HttpResponse
from django.test import override_settings
from django.urls import path
from django.utils.functional import SimpleLazyObject

from asyncopation import aq, async_atomic
from asyncopation.auth import alogin
from asyncopation.sessions.db import SessionStore
from asyncopation.testing import AsyncClient, capture_queries, rolled_back
from tests.support.asgi.run import HANDLERS, SESSIONS, Answer, Request, send_to
from tests.support.auth.live import SETTINGS, SavesInSync, written_columns
from tests.support.auth.processes import DJANGO_S, OURS
from tests.support.seeded import in_sync

django_auth: Any = auth

SITE: dict[str, Any] = {
    **SETTINGS,
    "ROOT_URLCONF": "tests.support.auth.site",
    "MIDDLEWARE": [SESSIONS, "django.contrib.auth.middleware.AuthenticationMiddleware"],
    "SESSION_ENGINE": "asyncopation.sessions.db",
    "AUTHENTICATION_BACKENDS": [OURS, DJANGO_S],
}


# -- views --------------------------------------------------------------------------------------------
async def me(request: Any) -> HttpResponse:
    user = await request.auser()
    return HttpResponse(user.username or "nobody")


async def permissions(request: Any) -> HttpResponse:
    user = await request.auser()
    return HttpResponse(",".join(sorted(await user.aget_all_permissions())))


async def login(request: Any) -> HttpResponse:
    user = await django_auth.aauthenticate(request, username="old", password="right")
    await alogin(request, user)
    return HttpResponse(user.username)


async def login_in_a_block_that_fails(request: Any) -> HttpResponse:
    key = request.session.session_key
    try:
        async with async_atomic():
            user = await django_auth.aauthenticate(request, username="old", password="right")
            await alogin(request, user)
            raise LookupError
    except LookupError:
        request.session = type(request.session)(key)
        request.session.accessed = True
    return HttpResponse("rolled back")


async def logout(request: Any) -> HttpResponse:
    await django_auth.alogout(request)
    return HttpResponse("bye")


VIEWS: list[Any] = [me, permissions, login, login_in_a_block_that_fails, logout]
urlpatterns = [path(f"{view.__name__}/", view) for view in VIEWS]


# -- requests -------------------------------------------------------------------------------------------
@dataclass
class Visit:
    body: str
    answer: Answer
    key: str | None  # of the session cookie that was sent back; "" when it was deleted


async def visit(view: str, key: str | None = None, **settings: Any) -> Visit:
    headers = ((b"cookie", f"sessionid={key}".encode()),) if key else ()
    with override_settings(**{**SITE, **settings}):
        answer = await send_to(HANDLERS["ours"](), Request(f"/{view}/", headers=headers))
    morsel = SimpleCookie("; ".join(answer.cookies)).get("sessionid")
    body = b"".join(m.get("body", b"") for m in answer.messages).decode()
    return Visit(body, answer, None if morsel is None else morsel.value)


def _log_in(username: str, backend: str, **settings: Any) -> str:
    """A session that Django's synchronous login made."""
    request: Any = mock.Mock(spec=["session", "META"], META={})
    request.session = DjangoStore()
    with override_settings(**{**SITE, **settings}):
        django_auth.login(request, User.objects.get(username=username), backend)
        request.session.save()
    return str(request.session.session_key)


async def logged_in(username: str, backend: str = OURS, **settings: Any) -> str:
    return await in_sync(lambda: _log_in(username, backend, **settings))


async def set_password_of(username: str) -> None:
    def save() -> None:
        user: Any = User.objects.get(username=username)
        user.set_password("new")
        user.save()

    with override_settings(**SETTINGS):
        await in_sync(save)


async def last_login_of(username: str) -> Any:
    return await in_sync(lambda: User.objects.get(username=username).last_login)


async def number_of_sessions() -> int:
    return await in_sync(Session.objects.count)


# -- `alogin()` beside Django's -------------------------------------------------------------------------
def _request(session: Any) -> Any:
    request: Any = mock.Mock(spec=["session", "META"], META={})
    request.session = session
    return request


@dataclass
class Login:
    """What a login left behind; keys are random, so only whether it changed."""

    data: dict[str, Any]
    has_a_new_key: bool
    old_row_is_left: bool
    has_last_login: bool
    signals: list[Any]


async def _login(call: Any, store: Any, before: str | None, backend: str | None) -> Login:
    """``before``: whose session it was, ``"guest"`` for a session without a user."""
    signals: list[Any] = []

    def receiver(sender: Any, request: Any, user: Any, **kwargs: Any) -> None:
        signals.append((sender.__name__, user.username))

    key = None
    if before == "guest":
        session = SessionStore()
        await session.aset("basket", 3)
        await session.asave()
        key = session.session_key
    elif before is not None:
        key = await logged_in(before)
    request = _request(store(key))
    user_logged_in.connect(receiver)
    try:
        with override_settings(**SITE):
            user = await aq(User.objects).aget(username="ann")
            await call(request, user, backend)
            data = dict(await request.session.aitems())
    finally:
        user_logged_in.disconnect(receiver)
    data["_auth_user_id"] = data["_auth_user_id"] == str(user.pk)
    old = await in_sync(lambda: Session.objects.filter(session_key=key).exists())
    return Login(
        data,
        request.session.session_key != key,
        old,
        await last_login_of("ann") is not None,
        signals,
    )


async def both_logins(before: str | None, backend: str | None) -> tuple[Login, Login]:
    """(ours, Django's), each from the same start."""
    ours = await _login(alogin, SessionStore, before, backend)
    await in_sync(lambda: User.objects.update(last_login=None))
    return ours, await _login(django_auth.alogin, DjangoStore, before, backend)


async def login_without_a_backend() -> list[Any]:
    """Two backends are listed, and the user does not name one."""
    raised = []
    with override_settings(**SITE):
        for call, store in [(alogin, SessionStore), (django_auth.alogin, DjangoStore)]:
            user = await aq(User.objects).aget(username="ann")
            try:
                await call(_request(store()), user)
            except ValueError as exc:
                raised.append((str(exc), user.last_login))
    return raised


async def columns_of_a_login(*, lazy: bool) -> list[list[str]]:
    """The columns of each UPDATE of the user. ``lazy``: the user is a ``SimpleLazyObject``, as ``request.user`` is."""
    with override_settings(**SITE):
        user: Any = await aq(User.objects).aget(username="ann")
        given = SimpleLazyObject(lambda: user) if lazy else user
        with capture_queries() as queries:
            await alogin(_request(SessionStore()), given, OURS)
    updates = [
        q.sql for q in queries if q.sql.startswith("UPDATE") and "auth_user" in q.sql.lower()
    ]
    return [[column.lower() for column in written_columns(sql)] for sql in updates]


async def login_inside_a_login() -> int:
    """An async receiver logs the same user in for another request, with Django's ``alogin()``: how often our
    connection updates the user."""
    inner = _request(DjangoStore())

    async def receiver(sender: Any, request: Any, user: Any, **kwargs: Any) -> None:
        if request is not inner:
            await django_auth.alogin(inner, user, OURS)

    user_logged_in.connect(receiver)
    try:
        return len(await columns_of_a_login(lazy=False))
    finally:
        user_logged_in.disconnect(receiver)


async def refused_login() -> tuple[str, dict[str, Any], int]:
    """The error for a user that ``asave()`` refuses, what is in the session after it, and the number of sessions."""
    session: Any = SessionStore()
    with override_settings(**SITE):
        user: Any = await aq(SavesInSync.objects).aget(username="ann")
        try:
            await alogin(_request(session), user, OURS)
        except NotImplementedError as exc:
            return str(exc), dict(await session.aitems()), await number_of_sessions()
    raise AssertionError("the login was not refused")


async def login_with_a_receiver_that_fails() -> tuple[str, Any]:
    def receiver(sender: Any, **kwargs: Any) -> None:
        raise LookupError("a receiver of the project")

    user_logged_in.connect(receiver)
    raised = ""
    try:
        with override_settings(**SITE):
            user = await aq(User.objects).aget(username="ann")
            await alogin(_request(SessionStore()), user, OURS)
    except LookupError as exc:
        raised = str(exc)
    finally:
        user_logged_in.disconnect(receiver)
    return raised, await last_login_of("ann")


async def cancelled_login(how: str) -> tuple[Any, bool]:
    """A login that is cancelled while a slow receiver runs in front of the one of ``last_login``; what is in the row
    once the thread of the receivers has ended, and whether the slow one was reached."""
    signal: Any = user_logged_in
    entered, leave, ended = threading.Event(), threading.Event(), threading.Event()

    def slow(sender: Any, **kwargs: Any) -> None:
        entered.set()
        leave.wait(10)

    def last(sender: Any, **kwargs: Any) -> None:
        ended.set()

    signal.connect(slow)
    signal.receivers.insert(0, signal.receivers.pop())
    signal.connect(last)

    async def login() -> None:
        user = await aq(User.objects).aget(username="ann")
        async with async_atomic() if how == "a block" else rolled_back():
            await alogin(_request(SessionStore()), user, OURS)

    try:
        with override_settings(**SITE):
            task = asyncio.create_task(login())
            assert await asyncio.to_thread(entered.wait, 10)
            task.cancel()
            await asyncio.wait([task])
            leave.set()
            assert await asyncio.to_thread(ended.wait, 10)
    finally:
        leave.set()
        signal.disconnect(slow)
        signal.disconnect(last)
    return await last_login_of("ann"), task.cancelled()


async def logins_of_nobody() -> list[tuple[str, str]]:
    """The errors of a login without a user: ours, then Django's, for ``None`` and for an anonymous user."""
    raised = []
    with override_settings(**SITE):
        for user in (None, AnonymousUser()):
            for call in (alogin, django_auth.alogin):
                try:
                    await call(_request(SessionStore()), user, OURS)
                except AttributeError as exc:
                    raised.append((type(exc).__name__, str(exc)))
    return raised


async def login_with_the_receiver_disconnected() -> Any:
    uid = {"dispatch_uid": "update_last_login"}
    signal: Any = user_logged_in
    before = list(signal.receivers)
    assert signal.disconnect(**uid)
    try:
        with override_settings(**SITE):
            user = await aq(User.objects).aget(username="ann")
            await alogin(_request(SessionStore()), user, OURS)
    finally:
        signal.receivers[:] = before
    return await last_login_of("ann")


# -- the test client --------------------------------------------------------------------------------------
@dataclass
class InATest:
    answer: Any
    body: str
    had_last_login: bool
    last_login_left: Any
    sessions_left: int


async def _by_password(client: Any) -> Any:
    return await client.alogin(username="ann", password="right")


async def _forced(client: Any) -> Any:
    return await client.aforce_login(await aq(User.objects).aget(username="ann"))


async def _by_a_view(client: Any) -> Any:
    return (await client.get("/login/")).content.decode()


CLIENT_LOGINS: dict[str, Callable[[Any], Awaitable[Any]]] = {
    "alogin": _by_password,
    "aforce_login": _forced,
    "a view": _by_a_view,
}


async def in_a_test(how: str) -> InATest:
    username = "old" if how == "a view" else "ann"
    with override_settings(**SITE):
        async with rolled_back():
            client: Any = AsyncClient()
            answer = await CLIENT_LOGINS[how](client)
            body = (await client.get("/me/")).content.decode()
            user = await aq(User.objects).aget(username=username)
    return InATest(
        answer,
        body,
        user.last_login is not None,
        await last_login_of(username),
        await number_of_sessions(),
    )


async def client_login_whose_write_fails() -> tuple[str, str]:
    """The error of ``aforce_login()``, and who the client is after it."""
    raised = ""
    with override_settings(**SITE):
        async with rolled_back():
            client: Any = AsyncClient()
            try:
                with mock.patch(
                    "asyncopation.auth.login.asave", side_effect=LookupError("no write")
                ):
                    await _forced(client)
            except LookupError as exc:
                raised = str(exc)
            return raised, (await client.get("/me/")).content.decode()

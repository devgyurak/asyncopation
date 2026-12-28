"""One request with a session through both handlers (ADR-0026 Decision 7): Django's with Django's database store, ours
with ours. Each side has a row of its own, made from the same data."""

from __future__ import annotations

import asyncio
import contextlib
import sys
from collections.abc import Awaitable, Callable, Generator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from http.cookies import SimpleCookie
from types import ModuleType
from typing import Any, ClassVar
from unittest import mock

from asgiref.sync import sync_to_async
from django.contrib.sessions.backends.db import SessionStore as DjangoStore
from django.contrib.sessions.models import Session
from django.db import transaction
from django.db.models.signals import post_save
from django.middleware.csrf import CSRF_SESSION_KEY
from django.test import override_settings
from django.utils import timezone

from tests.support.asgi.run import HANDLERS, SESSIONS, Answer, Request, send_to
from tests.support.asgi.site import WAITING
from tests.support.seeded import in_sync
from tests.support.sessions.live import empty_table
from tests.support.sessions.site import STORES

ENGINE = "tests_session_engine"
NOW = 1_900_000_000.0  # the clock of the dates in cookies


@contextlib.contextmanager
def engine(store: Any) -> Generator[None]:
    """``SESSION_ENGINE`` is a module with a ``SessionStore``."""
    module: Any = ModuleType(ENGINE)
    module.SessionStore = store
    with mock.patch.dict(sys.modules, {ENGINE: module}):
        yield


@dataclass
class Served:
    """What the client got, and what is in the table then: ``None`` instead of a row that is gone."""

    answer: Answer
    row: Any
    others: list[Any]
    # Of the cookie that was sent: what the next request reads with it, and its date.
    read_next: str | None = None
    expires: str = ""

    @property
    def visible(self) -> tuple[Any, ...]:
        return self.answer.visible, self.row, self.others, self.read_next, self.expires


def _stored() -> str:
    store = DjangoStore()
    store["k"] = "stored"
    store.save()
    return str(store.session_key)


def _content(row: Session) -> tuple[Any, int]:
    seconds = (row.expire_date - timezone.now()).total_seconds()
    data = DjangoStore().decode(row.session_data)
    if CSRF_SESSION_KEY in data:
        data[CSRF_SESSION_KEY] = "a random secret"
    return data, round(seconds / 100)


def _sent_cookie(answer: Answer) -> tuple[str, str]:
    """Its key and its date; empty when no key was sent."""
    morsel = SimpleCookie("; ".join(answer.cookies)).get("sessionid")
    if morsel is None or not morsel.value:
        return "", ""
    return morsel.value, morsel["expires"]


def _table(key: str) -> tuple[Any, list[Any]]:
    rows = {row.session_key: _content(row) for row in Session.objects.all()}
    return rows.pop(key, None), sorted(rows.values(), key=str)


async def _read_with(whose: str, key: str) -> str:
    """What the view ``read`` answers to a request with this cookie."""
    request = Request("/read/", headers=((b"cookie", f"sessionid={key}".encode()),))
    answer = await send_to(HANDLERS[whose](), request)
    return b"".join(message.get("body", b"") for message in answer.messages).decode()


async def serve(
    whose: str,
    view: str,
    *,
    store: str,
    cookie: bool,
    during: AbstractContextManager[Any] | None = None,
    **settings: Any,
) -> Served:
    """``during`` is entered for the request only, and not while the rows are made and read."""
    await empty_table()
    key = await in_sync(_stored)
    headers = ((b"cookie", f"sessionid={key}".encode()),) if cookie else ()
    with (
        engine(STORES[store][whose]),
        override_settings(
            **{
                "ROOT_URLCONF": "tests.support.sessions.site",
                "MIDDLEWARE": [SESSIONS],
                "SESSION_ENGINE": ENGINE,
                **settings,
            }
        ),
        mock.patch("time.time", return_value=NOW),
    ):
        with during or contextlib.nullcontext():
            answer = await send_to(HANDLERS[whose](), Request(f"/{view}/", headers=headers))
        row, others = await in_sync(lambda: _table(key))
        sent, expires = _sent_cookie(answer)
        read_next = await _read_with(whose, sent) if sent else None
    await empty_table()
    return Served(answer, row, others, read_next, expires)


@contextlib.contextmanager
def receiver(
    seen: list[Any], *, is_async: bool, signal: Any = post_save, fails: bool = False
) -> Generator[None]:
    """A receiver of the project. It notes in ``seen`` that Django committed, and whether it was called in a block."""

    def note(sender: Any, **kwargs: Any) -> None:
        in_block = transaction.get_connection().in_atomic_block
        transaction.on_commit(lambda: seen.append(("committed", in_block)))
        if fails:
            raise ValueError("a receiver")

    async def anote(sender: Any, **kwargs: Any) -> None:
        await sync_to_async(note)(sender, **kwargs)

    used = anote if is_async else note
    signal.connect(used, sender=Session)
    try:
        yield
    finally:
        signal.disconnect(used, sender=Session)


class Proxied(Session):
    class Meta:
        proxy = True
        app_label = "sessions"


class Router:
    asked: ClassVar[list[Any]] = []

    def db_for_write(self, model: Any, **hints: Any) -> None:
        self.asked.append((model.__name__, type(hints.get("instance")).__name__))


def _proxied(store: Any) -> Any:
    class SessionStore(store):
        def create_model_instance(self, data: Any) -> Any:
            obj = super().create_model_instance(data)
            obj.__class__ = Proxied
            return obj

        async def acreate_model_instance(self, data: Any) -> Any:
            obj = await super().acreate_model_instance(data)
            obj.__class__ = Proxied
            return obj

    return SessionStore


async def routed() -> dict[str, Any]:
    """What each store asks the router first, when it saves an instance of another class than its model."""
    asked = {}
    for whose, store in STORES["plain"].items():
        Router.asked.clear()
        session = _proxied(store)()
        with override_settings(DATABASE_ROUTERS=[f"{__name__}.Router"]):
            await session.aset("k", "v")
            await session.asave()
        asked[whose] = Router.asked[0]
    await empty_table()
    return asked


def synchronous(get_response: Callable[..., Any]) -> Callable[..., Any]:
    """A middleware of the project that knows no ``async``."""
    return lambda request: get_response(request)


def with_a_synchronous_one(*, inside: bool) -> list[str]:
    """``MIDDLEWARE`` with it behind the session middleware, or before it."""
    paths = [SESSIONS, f"{__name__}.synchronous"]
    return paths if inside else paths[::-1]


IN_THE_THREAD: dict[str, dict[str, Any]] = {
    "write_in_a_thread": {},
    "add_message": {
        "MIDDLEWARE": [SESSIONS, "django.contrib.messages.middleware.MessageMiddleware"],
        "MESSAGE_STORAGE": "django.contrib.messages.storage.session.SessionStorage",
    },
    "csrf_token": {
        "MIDDLEWARE": [SESSIONS, "django.middleware.csrf.CsrfViewMiddleware"],
        "CSRF_USE_SESSIONS": True,
    },
}
"""View -> its settings: something synchronous uses the session before it is saved on the loop."""


async def served(
    view: str, *, store: str = "plain", cookie: bool = True, **settings: Any
) -> tuple[Served, Served]:
    """(ours, Django's)."""
    return (
        await serve("ours", view, store=store, cookie=cookie, **settings),
        await serve("django", view, store=store, cookie=cookie, **settings),
    )


async def cancelled_in_the_save() -> tuple[Any, int]:
    """A client that disconnects after the UPDATE of its session and before the COMMIT: the row then, and the answer of a
    query that follows on the pool."""
    from asyncopation import aq, intercept

    async def hold(execute: Callable[..., Awaitable[Any]], sql: str, *args: Any) -> Any:
        result = await execute(sql, *args)
        if sql.startswith("UPDATE"):
            held.append(sql)
            WAITING[-1].set()  # the client disconnects
            await asyncio.Event().wait()
        return result

    held: list[str] = []
    await empty_table()
    key = await in_sync(_stored)
    cookie = (b"cookie", f"sessionid={key}".encode())
    request = Request("/write/", headers=(cookie,), disconnect="later")
    with (
        engine(STORES["plain"]["ours"]),
        override_settings(
            ROOT_URLCONF="tests.support.sessions.site", MIDDLEWARE=[SESSIONS], SESSION_ENGINE=ENGINE
        ),
        intercept(hold),
    ):
        async with asyncio.timeout(10):
            await send_to(HANDLERS["ours"](), request)
    assert len(held) == 1
    row, _ = await in_sync(lambda: _table(key))
    return row, await aq(Session.objects.all()).acount()

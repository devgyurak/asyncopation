"""One request with a session through both handlers (ADR-0026 Decision 7): Django's with Django's database store, ours
with ours. Each side has a row of its own, made from the same data."""

from __future__ import annotations

import asyncio
import contextlib
import sys
from collections.abc import Awaitable, Callable, Generator
from dataclasses import dataclass
from types import ModuleType
from typing import Any
from unittest import mock

from django.contrib.sessions.backends.db import SessionStore as DjangoStore
from django.contrib.sessions.models import Session
from django.middleware.csrf import CSRF_SESSION_KEY
from django.test import override_settings
from django.utils import timezone

from tests.support.asgi.run import HANDLERS, SESSIONS, Answer, Request, send_to
from tests.support.seeded import in_sync
from tests.support.sessions.live import empty_table
from tests.support.sessions.site import STORES

ENGINE = "tests_session_engine"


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

    @property
    def visible(self) -> tuple[Any, ...]:
        return self.answer.visible, self.row, self.others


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


def _table(key: str) -> tuple[Any, list[Any]]:
    rows = {row.session_key: _content(row) for row in Session.objects.all()}
    return rows.pop(key, None), sorted(rows.values(), key=str)


async def serve(whose: str, view: str, *, store: str, cookie: bool, **settings: Any) -> Served:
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
    ):
        answer = await send_to(HANDLERS[whose](), Request(f"/{view}/", headers=headers))
    row, others = await in_sync(lambda: _table(key))
    await empty_table()
    return Served(answer, row, others)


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
    """A request whose task is cancelled while the UPDATE of its session runs: the row then, and the answer of a
    query that follows on the pool."""
    from asyncopation import aq, intercept

    begun = asyncio.Event()

    async def hold(execute: Callable[..., Awaitable[Any]], sql: str, *args: Any) -> Any:
        if sql.startswith("UPDATE"):
            begun.set()
            await asyncio.Event().wait()
        return await execute(sql, *args)

    await empty_table()
    key = await in_sync(_stored)
    request = Request("/write/", headers=((b"cookie", f"sessionid={key}".encode()),))
    with (
        engine(STORES["plain"]["ours"]),
        override_settings(
            ROOT_URLCONF="tests.support.sessions.site", MIDDLEWARE=[SESSIONS], SESSION_ENGINE=ENGINE
        ),
        intercept(hold),
    ):
        task = asyncio.create_task(send_to(HANDLERS["ours"](), request))
        async with asyncio.timeout(10):
            await begun.wait()
        task.cancel()
        await asyncio.wait([task])
    row, _ = await in_sync(lambda: _table(key))
    return row, await aq(Session.objects.all()).acount()

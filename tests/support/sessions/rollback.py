"""Sessions in tests that roll back (ADR-0025, ADR-0026 Decision 4)."""

from __future__ import annotations

import contextlib
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any

from django.contrib.sessions.models import Session
from django.core.signals import request_started
from django.db.models.signals import post_save
from django.test import override_settings
from django.test.client import AsyncClientHandler

from asyncopation import TransactionEscapeError, aq
from asyncopation.testing import AsyncClient, rolled_back
from tests.support.asgi.run import SESSIONS
from tests.support.seeded import in_sync
from tests.support.sessions.requests import ENGINE, engine
from tests.support.sessions.site import STORES

SETTINGS: dict[str, Any] = {
    "ROOT_URLCONF": "tests.support.sessions.site",
    "MIDDLEWARE": [SESSIONS],
    "SESSION_ENGINE": "asyncopation.sessions.db",
}


@dataclass
class Seen:
    first: str
    second: str
    in_the_client: Any
    rows: int
    left: int


@contextlib.contextmanager
def receiver_for_all_models() -> Generator[list[str]]:
    """As audit and search packages connect one: without a sender."""
    called: list[str] = []

    def receiver(sender: Any, **kwargs: Any) -> None:
        called.append(sender.__name__)

    post_save.connect(receiver)
    try:
        yield called
    finally:
        post_save.disconnect(receiver)


async def status_of(view: str, *, store: str) -> int:
    """What the client of a test that rolls back gets with an engine of the project."""
    with (
        engine(STORES[store]["ours"]),
        override_settings(**{**SETTINGS, "SESSION_ENGINE": ENGINE}),
    ):
        async with rolled_back():
            return (await AsyncClient().get(f"/{view}/")).status_code


async def two_requests(middlewares: list[str] | None = None, *, first: str = "write") -> Seen:
    """The first request writes into a new session, the second one has its cookie."""
    with override_settings(**{**SETTINGS, "MIDDLEWARE": middlewares or [SESSIONS]}):
        async with rolled_back():
            client: Any = AsyncClient()
            wrote = await client.get(f"/{first}/")
            second = await client.get("/read/")
            session = await client.asession()
            seen = Seen(
                wrote.content.decode(),
                second.content.decode(),
                await session.aget("k"),
                await aq(Session.objects.all()).acount(),
                -1,
            )
    seen.left = await in_sync(Session.objects.count)
    return seen


async def then(view: str, **settings: Any) -> tuple[str, str]:
    """After a request that wrote the session comes one to ``view``, with its cookie: its answer or error, and what the
    session holds then."""
    with override_settings(**{**SETTINGS, **settings}):
        async with rolled_back():
            client: Any = AsyncClient()
            await client.get("/write/")
            try:
                answer = (await client.get(f"/{view}/")).content.decode()
            except TransactionEscapeError as error:
                answer = str(error)
            return answer, await (await client.asession()).aget("k")


async def started_by(client: Any) -> list[str]:
    """The calls of a receiver of ``request_started`` that a project connected for the handler of Django's client."""
    called: list[str] = []

    def receiver(sender: Any, **kwargs: Any) -> None:
        called.append("request_started")

    request_started.connect(receiver, sender=AsyncClientHandler)
    try:
        with override_settings(**{**SETTINGS, "MIDDLEWARE": []}):
            await client().get("/nothing/")
    finally:
        request_started.disconnect(receiver, sender=AsyncClientHandler)
    return called

"""Sessions in tests that roll back (ADR-0025, ADR-0026 Decision 4)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.contrib.sessions.models import Session
from django.test import override_settings

from asyncopation import aq
from asyncopation.testing import AsyncClient, rolled_back
from tests.support.asgi.run import SESSIONS
from tests.support.seeded import in_sync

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


async def two_requests() -> Seen:
    """The first request writes into a new session, the second one has its cookie."""
    with override_settings(**SETTINGS):
        async with rolled_back():
            client: Any = AsyncClient()
            first = await client.get("/write/")
            second = await client.get("/read/")
            session = await client.asession()
            seen = Seen(
                first.content.decode(),
                second.content.decode(),
                await session.aget("k"),
                await aq(Session.objects.all()).acount(),
                -1,
            )
    seen.left = await in_sync(Session.objects.count)
    return seen

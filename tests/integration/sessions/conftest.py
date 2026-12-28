"""Fixtures of the session engine tests (ADR-0026)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from tests.support.alist_env import prepare_registry, release_drivers
from tests.support.sessions.live import empty_table


@pytest.fixture
async def session_env(
    seeded_db: None, lifecycle_configured: None, django_db_blocker: Any
) -> AsyncIterator[None]:
    """A configured registry and an empty session table. Tests may write to that table only: it is no part of the seed,
    so that ``writable_db`` would restore all the others for nothing. It is emptied again once the drivers are closed, so
    that none of them holds a lock on it."""
    with django_db_blocker.unblock():
        await empty_table()
        prepare_registry()
        yield
        await release_drivers()
        await empty_table()

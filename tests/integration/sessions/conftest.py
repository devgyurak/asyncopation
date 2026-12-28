"""Fixtures of the session engine tests (ADR-0026)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from tests.support.alist_env import prepare_registry, release_drivers
from tests.support.sessions.live import empty_table


@pytest.fixture
async def session_env(readonly_db: None, lifecycle_configured: None) -> AsyncIterator[None]:
    """A configured registry and an empty session table, which is no part of the seed; it is emptied again once
    the drivers are closed, so that none of them holds a lock on it."""
    await empty_table()
    prepare_registry()
    yield
    await release_drivers()
    await empty_table()

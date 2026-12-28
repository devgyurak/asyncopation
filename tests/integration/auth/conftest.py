"""Fixtures of the authentication tests (ADR-0026)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from tests.support.alist_env import prepare_registry, release_drivers
from tests.support.auth.live import create_users, delete_users


@pytest.fixture
async def users(readonly_db: None, lifecycle_configured: None) -> AsyncIterator[None]:
    """A configured registry and the users of ``tests.support.auth.live``, which are no part of the seed; they are
    deleted once the drivers are closed, so that none of them holds a lock."""
    await create_users()
    prepare_registry()
    yield
    await release_drivers()
    await delete_users()

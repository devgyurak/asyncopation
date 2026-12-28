"""Fixtures of the authentication tests (ADR-0026)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from tests.support.alist_env import prepare_registry, release_drivers
from tests.support.auth.live import create_users, delete_users


@pytest.fixture
async def users(
    seeded_db: None, lifecycle_configured: None, django_db_blocker: Any
) -> AsyncIterator[None]:
    """A configured registry and the users of ``tests.support.auth.live``. Tests may write to the tables of users and
    sessions only: they are no part of the seed, so that ``writable_db`` would restore all the others for nothing. They
    are emptied once the drivers are closed, so that none of them holds a lock."""
    with django_db_blocker.unblock():
        await create_users()
        prepare_registry()
        yield
        await release_drivers()
        await delete_users()

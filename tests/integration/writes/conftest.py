"""Fixtures for the write tests (ADR-0014): a configured registry over the writable seed."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from tests.support.alist_env import prepare_registry, release_drivers


@pytest.fixture
async def write_env(writable_db: None, lifecycle_configured: None) -> AsyncIterator[None]:
    """A configured registry; drivers opened lazily are closed afterwards, then the seed is
    restored (``writable_db``)."""
    prepare_registry()
    yield
    await release_drivers()

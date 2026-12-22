"""Fixtures for the ``aq(qs).adelete()`` integration tests (ADR-0013): a configured registry over
the writable seed, re-seeded after each test."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from tests.support.alist_env import prepare_registry, release_drivers


@pytest.fixture
async def delete_env(writable_db: None, lifecycle_configured: None) -> AsyncIterator[None]:
    """A configured registry; drivers opened lazily are closed afterwards, then the seed is
    restored (``writable_db``)."""
    prepare_registry()
    yield
    await release_drivers()


@pytest.fixture
async def two_alias_delete_env(
    writable_db: None, lifecycle_configured: None
) -> AsyncIterator[None]:
    """``delete_env`` with a second alias ``other`` copied from ``default`` (the same test database,
    a pool of its own)."""
    from tests.support.transaction.live_aliases import alias_copy

    with alias_copy():
        prepare_registry()
        yield
        await release_drivers()

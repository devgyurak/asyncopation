"""Fixtures for the engine write-path integration tests (ADR-0013 Decision 8): a configured
registry over the writable seed, re-seeded after each test."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import pytest

from tests.support.alist_env import prepare_registry, release_drivers


@pytest.fixture
async def write_env(writable_db: None, lifecycle_configured: None) -> AsyncIterator[None]:
    """A configured registry; drivers opened lazily are closed afterwards, then the seed is
    restored (``writable_db``)."""
    prepare_registry()
    yield
    await release_drivers()


@pytest.fixture
def mti_tables(write_env: None) -> Iterator[None]:
    """The tables of the throwaway ``Kid(Base, Extra)`` models (an MTI ancestor off the pk chain),
    created with rows before the test and dropped after it (review M6 of #22)."""
    from tests.support.engine.mti_writes import create_tables, drop_tables

    try:
        create_tables()
        yield
    finally:
        drop_tables()

"""Fixtures for the async_atomic integration tests: a vendor-neutral scratch table on the live
test database and a configured registry (default pool, a pool of one connection, or a second
alias on the same database)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from tests.support.alist_env import prepare_registry, release_drivers
from tests.support.transaction.live_sql import create_table, drop_table


@pytest.fixture
async def tx_table(readonly_db: None) -> AsyncIterator[str]:
    """The scratch table (the committed seed is never touched). Set up before the registry, so it
    is dropped after the drivers were closed (no pooled session can still hold a lock on it)."""
    table = await create_table()
    yield table
    await drop_table()


@pytest.fixture
async def table(tx_table: str, lifecycle_configured: None) -> AsyncIterator[str]:
    """The scratch table and a configured registry with the default pool; drivers opened lazily
    are closed afterwards."""
    prepare_registry()
    yield tx_table
    await release_drivers()


@pytest.fixture
async def single_pool(tx_table: str, lifecycle_configured: None) -> AsyncIterator[str]:
    """`table` with a pool of exactly one connection: the next borrower gets the connection the
    block held (or its replacement)."""
    from tests.support.lifecycle.live import patched_alias_settings
    from tests.support.transaction.live_sql import single_pool_settings

    with patched_alias_settings("default", **single_pool_settings()):
        prepare_registry()
        yield tx_table
        await release_drivers()


@pytest.fixture
async def impatient_pool(tx_table: str, lifecycle_configured: None) -> AsyncIterator[str]:
    """`single_pool` with an acquire timeout of half a second."""
    from tests.support.lifecycle.live import patched_alias_settings
    from tests.support.transaction.live_sql import single_pool_settings

    with patched_alias_settings("default", **single_pool_settings(timeout=0.5)):
        prepare_registry()
        yield tx_table
        await release_drivers()


@pytest.fixture
async def buffered_single_pool(tx_table: str, lifecycle_configured: None) -> AsyncIterator[str]:
    """`single_pool` with `DISABLE_SERVER_SIDE_CURSORS`: streams are chunked client-side."""
    from tests.support.lifecycle.live import patched_alias_settings
    from tests.support.transaction.live_sql import single_pool_settings

    with patched_alias_settings(
        "default", DISABLE_SERVER_SIDE_CURSORS=True, **single_pool_settings()
    ):
        prepare_registry()
        yield tx_table
        await release_drivers()


@pytest.fixture
async def two_aliases(tx_table: str, lifecycle_configured: None) -> AsyncIterator[str]:
    """`table` with a second alias `other` copied from `default` (the same test database, a pool of
    its own): the registry is configured for both, and the drivers of both are closed afterwards."""
    from tests.support.transaction.live_aliases import alias_copy

    with alias_copy():
        prepare_registry()
        yield tx_table
        await release_drivers()


@pytest.fixture
async def own_write_env(writable_db: None, lifecycle_configured: None) -> AsyncIterator[None]:
    """A configured registry over the writable seed (a raw write into a harness table)."""
    prepare_registry()
    yield
    await release_drivers()


@pytest.fixture
async def django_beside(own_write_env: None) -> AsyncIterator[None]:
    """`own_write_env` for tests that also call Django's `a*` methods."""
    from tests.support.transaction.live_django import close_django_s_connection

    yield
    await close_django_s_connection()

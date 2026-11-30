"""Fixtures for the connection-proxy measurements (issue #89, `make test-proxy`).

The measurements rely on PgBouncer handing server connections to *their* clients only, and some
change PgBouncer-wide settings: one run at a time (`exclusive_proxy_run`), each test scrubbed after.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from harness.settings import PROXY
from tests.support.drivers import (
    create_scratch_table,
    drop_scratch_table,
    install_slow_commit,
    open_driver,
)
from tests.support.drivers.admin import temporary_role
from tests.support.proxy import SINGLE, reset_proxy_settings


@pytest.fixture(scope="session")
async def proxy_reset(django_db_setup: None) -> None:
    """The measurements start from PgBouncer's configured state (the run already holds the lock,
    `exclusive_proxy_run` in tests/integration/conftest.py)."""
    if PROXY is not None:
        await reset_proxy_settings()


@pytest.fixture(autouse=True)
async def scrubbed(proxy_reset: None) -> AsyncIterator[None]:
    """No state a measurement left on PgBouncer's server connections outlives its test, also
    when the test failed before its scenario cleaned up."""
    yield
    if PROXY is not None:
        await reset_proxy_settings()  # max_prepared_statements as configured, then scrub


@pytest.fixture
async def single_driver(django_db_setup: None) -> AsyncIterator[Any]:
    """The driver through the proxy with exactly one client connection."""
    async with open_driver(pool=SINGLE) as driver:
        yield driver


@pytest.fixture
async def scratch(django_db_setup: None) -> AsyncIterator[str]:
    table = await create_scratch_table()
    yield table
    await drop_scratch_table()


@pytest.fixture
async def slow_commit_table(scratch: str) -> str:
    """`scratch` with a deferred trigger that makes `COMMIT` of an insert sleep."""
    await install_slow_commit(scratch)
    return scratch


@pytest.fixture
async def role(django_db_setup: None) -> AsyncIterator[str]:
    """A role for `OPTIONS["assume_role"]` (dropped after the scenario scrubbed its sessions)."""
    async with temporary_role("asyncopation_proxy_role") as name:
        yield name

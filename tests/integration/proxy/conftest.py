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

# libpq sends these as startup parameters (PGSERVICE can supply them from a service file): a shell
# that sets one would change what the raw clients of the measurements start with (and PgBouncer
# refuses PGOPTIONS and PGGEQO). Only the measurements compare against server defaults; elsewhere
# such a variable fails loudly or does not matter.
_LIBPQ_SESSION_VARIABLES = (
    "PGAPPNAME",
    "PGCLIENTENCODING",
    "PGDATESTYLE",
    "PGTZ",
    "PGGEQO",
    "PGOPTIONS",
    "PGSERVICE",
)


@pytest.fixture(autouse=True)
def plain_libpq_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Raw clients start with the server's defaults, whatever the shell sets."""
    for name in _LIBPQ_SESSION_VARIABLES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
async def scrubbed(django_db_setup: None) -> AsyncIterator[None]:
    """No state a measurement left on PgBouncer's server connections outlives its test, also
    when the test failed before its scenario cleaned up (the run started from PgBouncer's
    configured state: `exclusive_proxy_run` in tests/integration/conftest.py)."""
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

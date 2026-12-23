"""Fixtures for the ProxySQL measurements (issue #89, `make proxysql-up`, `make test-proxysql`)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from tests.support.mysql_env import create_scratch_table, drop_scratch_table


@pytest.fixture(autouse=True)
def scrubbed() -> None:
    """Replaces PgBouncer's: a scenario restores the variables it sets, and no session state outlives
    its client (`test_proxysql_sessions.py`)."""


@pytest.fixture
async def scratch(django_db_setup: None) -> AsyncIterator[str]:
    table = await create_scratch_table()
    yield table
    await drop_scratch_table()

"""Fixtures for the lifecycle, executor and hook integration tests: the real engine of the
configured backend behind a spy."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import pytest

from tests.support.lifecycle.fakes import Recorder
from tests.support.lifecycle.live import spied_live_engine
from tests.support.live_backend import Sessions, tagged_sessions


@pytest.fixture
def sessions() -> Iterator[Sessions]:
    """The server sessions the test's pool opens: tagged with a unique `application_name` on
    PostgreSQL, recorded by thread id on MySQL/MariaDB."""
    with tagged_sessions() as tagged:
        yield tagged


@pytest.fixture
def app_name(sessions: Sessions) -> str | None:
    """The `application_name` of the test's PostgreSQL sessions (None on MySQL/MariaDB)."""
    return sessions.application_name


@pytest.fixture
async def spy_env(
    lifecycle_configured: None,
    readonly_db: None,
    monkeypatch: pytest.MonkeyPatch,
    sessions: Sessions,
) -> AsyncIterator[Recorder]:
    """The configured backend's real engine, recorded; the test's sessions countable through
    `sessions`; registry empty and NOT configured (the test calls `configure()`)."""
    async with spied_live_engine(monkeypatch) as recorder:
        yield recorder


@pytest.fixture
def spy(spy_env: Recorder) -> Recorder:
    """`spy_env` after `configure()` against the live (test) database settings."""
    from asyncopation.connection import configure

    configure()
    return spy_env


@pytest.fixture
def tight_spy(spy_env: Recorder, lifecycle_configured: None) -> Iterator[Recorder]:
    """`spy` with a pool of exactly one connection (a second borrower has to wait for it)."""
    from asyncopation.connection import configure
    from tests.support.lifecycle.live import patched_alias_settings
    from tests.support.transaction.live_sql import single_pool_settings

    with patched_alias_settings("default", **single_pool_settings()):
        configure()
        yield spy_env

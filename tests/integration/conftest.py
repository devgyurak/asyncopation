"""Integration-wide guards: no test may leave a driver in the process-global registry; a run
behind a connection proxy has the proxy to itself."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator

import pytest

from harness.catalog.models import Author, Tag
from harness.settings import PROXY, VENDOR
from tests.conftest import Differential
from tests.support.alist_env import asyncopation_runner, prepare_registry, release_drivers
from tests.support.lifecycle.checks import assert_registry_clean
from tests.support.related_managers import isolated_content_type_cache, warm_content_type_cache
from tests.support.seeded import (
    seeded_author_with_books,
    seeded_book_pk,
    seeded_edition_keys,
    seeded_tag_with_peer,
)


@pytest.fixture(scope="session", autouse=True)
def no_workers_where_they_would_share() -> None:
    """Each worker of pytest-xdist has a test database of its own, but on Oracle all would use the tables of
    one user, and behind a proxy all would change the settings of one proxy."""
    if "PYTEST_XDIST_WORKER" in os.environ and (VENDOR == "oracle" or PROXY is not None):
        pytest.fail(
            "run the integration tests without -n on Oracle and behind a proxy", pytrace=False
        )


@pytest.fixture(scope="session", autouse=True)
def exclusive_proxy_run(no_workers_where_they_would_share: None) -> Iterator[None]:
    """Behind a proxy (`ASYNCOPATION_DB_PROXY`, issue #89) the whole run holds a lock: the
    measurements change proxy-wide settings and leave state on server connections that every
    other test through the same proxy could get. A second run stops before any test."""
    if PROXY is None:
        yield
        return
    from tests.support.proxy_run import hold_measurement_lock, reset_proxy_state

    with hold_measurement_lock() as acquired:
        if not acquired:
            pytest.exit(
                "another run is using the proxy services: run `make test-proxy` (or any "
                "ASYNCOPATION_DB_PROXY run) one at a time - docs/proxy-measurements.md",
                returncode=1,
            )
        reset_proxy_state()  # what an aborted earlier run may have left on the proxy
        yield


@pytest.fixture(scope="session", autouse=True)
def oracle_accepts_connections(no_workers_where_they_would_share: None) -> Iterator[None]:
    """On Oracle the listener refuses connections when many are opened in a short time."""
    if VENDOR != "oracle":
        yield
        return
    from harness.oracle_listener import informed_listener

    with informed_listener():
        yield


@pytest.fixture(autouse=True)
async def registry_left_clean() -> AsyncIterator[None]:
    """Torn down last: records leftover entries (including pools of loops that were closed
    without `close()`) BEFORE resetting, and fails the test when there are any."""
    yield
    await assert_registry_clean()


@pytest.fixture
async def async_env(lifecycle_configured: None, readonly_db: None) -> AsyncIterator[None]:
    """A configured registry; drivers opened lazily by `aq(...)` calls are closed afterwards."""
    prepare_registry()
    yield
    await release_drivers()


@pytest.fixture
def differential(async_env: None) -> Differential:
    """`await differential(build, op="list")` - sync ORM vs Asyncopation, with driver cleanup."""
    return asyncopation_runner()


@pytest.fixture
async def edition_keys(async_env: None) -> list[tuple[int, int]]:
    """Composite primary keys of seeded editions, read from the database."""
    return await seeded_edition_keys()


@pytest.fixture
async def author_with_books(async_env: None) -> Author:
    """A seeded author that has books, read from the database."""
    return await seeded_author_with_books()


@pytest.fixture
async def tag_with_peer(async_env: None) -> tuple[Tag, str]:
    """A seeded tag and the name of another tag on one of its books, read from the database."""
    return await seeded_tag_with_peer()


@pytest.fixture
async def book_pk(async_env: None) -> int:
    """The primary key of the first seeded book, read from the database."""
    return await seeded_book_pk()


@pytest.fixture
def isolated_content_types(readonly_db: None) -> Iterator[None]:
    """An empty ContentType cache for the test; what it held before is restored afterwards. After
    `readonly_db`, whose seeding looks ContentTypes up and would fill it again."""
    with isolated_content_type_cache():
        yield


@pytest.fixture
async def warm_content_types(async_env: None, isolated_content_types: None) -> None:
    """The ContentType cache filled (by the sync ORM) for the generic-relation models."""
    await warm_content_type_cache()

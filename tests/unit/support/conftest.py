"""Fixtures for the tests of `tests/support/lifecycle` itself (shared with the connection tests)."""

from collections.abc import Iterator

import pytest

from tests.unit.connection import conftest as lifecycle_fixtures

fake = lifecycle_fixtures.fake
configured = lifecycle_fixtures.configured
opened = lifecycle_fixtures.opened
opening = lifecycle_fixtures.opening


@pytest.fixture
def default_wrapper() -> Iterator[None]:
    """The shared PostgreSQL compile-only wrapper of `default` may be built by the test; it is
    forgotten afterwards."""
    from tests.support.compile_wrappers import clear_alias

    yield
    clear_alias("default")

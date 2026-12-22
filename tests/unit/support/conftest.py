"""Fixtures for the tests of `tests/support/lifecycle` and `tests/support/executors` themselves
(shared with the connection tests)."""

from collections.abc import Iterator

import pytest

from tests.unit.connection import conftest as lifecycle_fixtures
from tests.unit.engine import conftest as engine_fixtures

fake = lifecycle_fixtures.fake
configured = lifecycle_fixtures.configured
opened = lifecycle_fixtures.opened
opening = lifecycle_fixtures.opening
execenv = lifecycle_fixtures.execenv
compile_env = engine_fixtures.compile_env  # the afetch helpers' self-tests


@pytest.fixture
def default_wrapper() -> Iterator[None]:
    """The shared PostgreSQL compile-only wrapper of `default` may be built by the test; it is
    forgotten afterwards."""
    from tests.support.compile_wrappers import clear_alias

    yield
    clear_alias("default")

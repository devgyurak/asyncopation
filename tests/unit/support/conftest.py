"""Fixtures for the tests of `tests/support/lifecycle` and `tests/support/executors` themselves
(shared with the connection tests)."""

from tests.unit.connection import conftest as lifecycle_fixtures
from tests.unit.engine import conftest as engine_fixtures

fake = lifecycle_fixtures.fake
configured = lifecycle_fixtures.configured
opened = lifecycle_fixtures.opened
opening = lifecycle_fixtures.opening
execenv = lifecycle_fixtures.execenv
compile_env = engine_fixtures.compile_env  # the afetch helpers' self-tests

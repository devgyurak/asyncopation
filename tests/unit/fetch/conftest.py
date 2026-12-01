"""Fixtures for the `afetch()` unit tests: the engine's `compile_env` (a recording driver behind
the default alias, a real PostgreSQL compile-only wrapper)."""

from tests.unit.engine.conftest import compile_env

__all__ = ["compile_env"]

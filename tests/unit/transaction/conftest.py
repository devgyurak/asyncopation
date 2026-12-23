"""Fixtures for the `async_atomic` unit tests (ADR-0011): the executor environment of the connection
tests (aliases `default` and `other` on gated `RecordingDriver`s) and the compile environment of
the engine tests (for the shared runner contract)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import pytest

from tests.support.compile_wrappers import clear_alias
from tests.support.engine.evaluate import ALIAS, CompileEnv, install_compile_environment
from tests.support.executors.fakes import (
    ExecEnv,
    finish_executor_test,
    install_executor_environment,
)
from tests.support.hooks.events import global_observers_left
from tests.support.lifecycle.checks import dispose_environment
from tests.support.lifecycle.fakes import FakeEnv, install_fake_environment


@pytest.fixture
async def fake(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeEnv]:
    """Fake engine + DATABASES (aliases `default`, `other`); registry empty and unconfigured."""
    env = install_fake_environment(monkeypatch)
    yield env
    await dispose_environment()


@pytest.fixture
async def execenv(fake: FakeEnv, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[ExecEnv]:
    """Aliases `default` and `other` served by gated `RecordingDriver`s; configured, not opened.
    At teardown nothing may be in flight."""
    env = install_executor_environment(fake, monkeypatch)
    yield env
    finish_executor_test(env, leaves_in_flight=False)


@pytest.fixture
def sync_execenv(fake: FakeEnv, monkeypatch: pytest.MonkeyPatch) -> ExecEnv:
    """`execenv` for a test that runs (and closes) event loops of its own; what such a loop leaves in
    flight goes with its registry entry."""
    return install_executor_environment(fake, monkeypatch)


@pytest.fixture
async def compile_env(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[CompileEnv]:
    """`default` served by a gated RecordingDriver with a real PostgreSQL compile-only wrapper
    (what `run_core` needs); `pin()` works on it too, so both loops run on one environment."""
    fake = install_fake_environment(monkeypatch)
    env = install_compile_environment(fake, monkeypatch)
    yield env
    finish_executor_test(env, leaves_in_flight=False)
    clear_alias(ALIAS)
    await dispose_environment()


@pytest.fixture(autouse=True)
def no_global_observer_left() -> Iterator[None]:
    """A test must remove every global observer and interceptor it added (ADR-0005)."""
    yield
    left = global_observers_left()
    assert left == (), f"global observers or interceptors left registered by the test: {left}"

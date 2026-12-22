"""Fixtures shared by the DB-free unit tests."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import pytest

from tests.support.compile_wrappers import clear_alias, unique_alias
from tests.support.engine.evaluate import ALIAS, CompileEnv, install_compile_environment
from tests.support.engine.prefetching import answer_connections_with_wrappers
from tests.support.executors.fakes import finish_executor_test
from tests.support.lifecycle.checks import dispose_environment
from tests.support.lifecycle.fakes import install_fake_environment


@pytest.fixture
def alias() -> Iterator[str]:
    """A throwaway connection alias; any wrapper left installed is removed afterwards."""
    name = unique_alias()
    yield name
    clear_alias(name)


@pytest.fixture
async def compile_env(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[CompileEnv]:
    """`default` served by a gated RecordingDriver; the injected wrapper is the PostgreSQL one
    (the engine tests and the `aprime_content_types` tests)."""
    fake = install_fake_environment(monkeypatch)
    env = install_compile_environment(fake, monkeypatch)
    yield env
    finish_executor_test(env, leaves_in_flight=False)
    clear_alias(ALIAS)
    await dispose_environment()


@pytest.fixture
def related_managers(compile_env: CompileEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """Django's related managers can be built although the engine of ``compile_env`` is a fake."""
    answer_connections_with_wrappers(monkeypatch)

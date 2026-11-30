from collections.abc import AsyncIterator, Iterator

import pytest

from asyncopation.testing import RecordingDriver
from tests.support.executors.fakes import (
    ExecEnv,
    finish_executor_test,
    install_executor_environment,
)
from tests.support.hooks.events import global_observers_left
from tests.support.lifecycle.checks import dispose_environment
from tests.support.lifecycle.fakes import FakeEnv, install_fake_environment


@pytest.fixture
async def driver() -> AsyncIterator[RecordingDriver]:
    """An opened recording driver (connections and capabilities need `open()`)."""
    recording = RecordingDriver()
    await recording.open()
    yield recording
    await recording.close()


@pytest.fixture
async def execenv(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[ExecEnv]:
    """Aliases `default` and `other` served by gated `RecordingDriver`s, configured (the capture
    tests run executor calls). At teardown nothing may be in flight."""
    from django.conf import settings
    from django.db import connections

    fake: FakeEnv = install_fake_environment(monkeypatch)
    # The fake aliases live in `connections.settings`; the capture checks its alias against the
    # public `settings.DATABASES`, so mirror them there.
    monkeypatch.setattr(settings, "DATABASES", dict(connections.settings))
    env = install_executor_environment(fake, monkeypatch)
    yield env
    finish_executor_test(env, leaves_in_flight=False)
    await dispose_environment()


@pytest.fixture(autouse=True)
def no_global_observer_left() -> Iterator[None]:
    """A test must not leave a global observer or interceptor registered (ADR-0005)."""
    yield
    left = global_observers_left()
    assert left == (), f"global observers or interceptors left registered by the test: {left}"

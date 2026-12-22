"""Lifecycle helpers for every backend: the spy that wraps the configured backend's real engine and
the settings overrides of an alias (moved out of `tests.support.lifecycle.postgres` in #7b)."""

from __future__ import annotations

import contextlib
import copy
import dataclasses
from collections.abc import AsyncGenerator, Generator
from typing import Any
from unittest import mock

from tests.support.lifecycle.fakes import PG_ENGINE, Prepared, Recorder


class CountingDriver:
    """Delegates to a real driver and counts open/close (psycopg itself is never patched)."""

    def __init__(self, inner: Any, recorder: Recorder) -> None:
        self._inner = inner
        self._recorder = recorder

    async def open(self) -> None:
        self._recorder.open_attempts += 1
        await self._inner.open()
        self._recorder.opens += 1

    async def close(self) -> None:
        self._recorder.closes += 1
        await self._inner.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


@contextlib.asynccontextmanager
async def spied_live_engine(monkeypatch: Any) -> AsyncGenerator[Recorder]:
    """The configured backend's real engine behind a spy (through `monkeypatch`), the registry
    empty and NOT configured; on exit the lifecycle is torn down and the injected compile wrapper
    forgotten. The `spy_env` fixture and the module-scoped live scenarios build on it."""
    from asyncopation.connection import registry
    from tests.support.lifecycle.checks import teardown_lifecycle
    from tests.support.live_backend import forget_wrapper, live_engine

    registry.reset()  # an earlier test's configuration or entries must not leak in
    recorder = Recorder()
    install_spy_engine(monkeypatch, recorder, live_engine())
    forget_wrapper("default")
    try:
        yield recorder
    finally:
        await teardown_lifecycle()
        forget_wrapper("default")


def install_spy_engine(monkeypatch: Any, recorder: Recorder, engine_key: str = PG_ENGINE) -> None:
    """Wrap a real engine (PostgreSQL by default) so that every prepare/build/open/probe is
    recorded."""
    from asyncopation.connection import engines

    real = engines.FACTORIES[engine_key]()

    def prepare(alias: str, settings_dict: dict[str, Any], *, use_tz: bool, time_zone: str):
        recorder.prepares.append(Prepared(alias, settings_dict["NAME"], use_tz, time_zone))
        inner = real.prepare(alias, settings_dict, use_tz=use_tz, time_zone=time_zone)

        def factory() -> CountingDriver:
            driver = CountingDriver(inner(), recorder)
            recorder.built.append(driver)
            return driver

        return factory

    def probe(driver: Any) -> Any:
        recorder.probes += 1
        return real.probe(driver)

    def inject(alias: str, settings_dict: dict[str, Any], info: Any) -> Any:
        recorder.injects.append((alias, info))
        return real.inject(alias, settings_dict, info)

    spy = dataclasses.replace(real, prepare=prepare, probe=probe, inject=inject)
    monkeypatch.setitem(engines.FACTORIES, engine_key, lambda: spy)


@contextlib.contextmanager
def patched_alias_settings(alias: str = "default", **overrides: Any) -> Generator[None]:
    """Django's configured settings with `overrides` applied to `alias` (e.g. a wrong PASSWORD)."""
    from django.db import connections

    databases = copy.deepcopy(dict(connections.settings))
    databases[alias].update(overrides)
    with mock.patch.dict(connections.__dict__, {"settings": databases}):
        yield


def live_database_name(alias: str = "default") -> str:
    from django.db import connections

    return connections.settings[alias]["NAME"]


async def rename_then_restore(recorder: Recorder) -> None:
    """configure() against a renamed database, then again against the live (test) name."""
    from asyncopation.connection import configure

    with patched_alias_settings("default", NAME="renamed_before_test_db"):
        configure()
    configure()


async def ensure_after_rename(alias: str = "default") -> Any:
    """`configure()` against the live name, rename `NAME`, then open: raises (fail closed)."""
    from asyncopation.connection import configure
    from asyncopation.connection.lifecycle import ensure_driver

    configure()
    with patched_alias_settings(alias, NAME="renamed_after_configure"):
        return await ensure_driver(alias)


def alias_value_during_and_after(
    key: str, value: Any, alias: str = "default"
) -> tuple[Any, Any, Any]:
    """`DATABASES[alias][key]` before, inside and after `patched_alias_settings(alias, key=value)`."""
    from django.db import connections

    before = connections.settings[alias].get(key)
    with patched_alias_settings(alias, **{key: value}):
        during = connections.settings[alias].get(key)
    return before, during, connections.settings[alias].get(key)


def other_alias_value_during(key: str, value: Any, alias: str, other: str) -> tuple[Any, Any]:
    """`DATABASES[other][key]` before and inside a patch of `alias`."""
    from django.db import connections

    before = connections.settings[other].get(key)
    with patched_alias_settings(alias, **{key: value}):
        during = connections.settings[other].get(key)
    return before, during

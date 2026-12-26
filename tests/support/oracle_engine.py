"""The Oracle engine of ``connection.engines`` with the stand-in server."""

from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace
from typing import Any

from asyncopation.connection.engines import FACTORIES
from asyncopation.drivers.oracle import OracleDriver
from tests.support.oracle_fakes import SETTINGS, opened

ORACLE_ENGINE = "django.db.backends.oracle"


def oracle_engine() -> Any:
    return FACTORIES[ORACLE_ENGINE]()


def prepared_driver(**changes: Any) -> Any:
    """What ``prepare()`` and the factory it returns make of a ``DATABASES`` entry."""
    prepare = oracle_engine().prepare
    return prepare("default", {**SETTINGS, **changes}, use_tz=True, time_zone="UTC")()


async def probed_wrapper(version: str) -> tuple[Any, Any]:
    """The server info of an open driver, and the wrapper it is injected into."""
    engine, context = oracle_engine(), opened()
    context.world.version = version
    async with context as (driver, _world):
        info = engine.probe(driver)
    return info, engine.inject("default", {**SETTINGS, "ENGINE": ORACLE_ENGINE}, info)


NO_ORACLE = SimpleNamespace(server_data=None)


def is_oracle_driver(driver: Any) -> bool:
    return isinstance(driver, OracleDriver)


def loads_oracledb(statement: str) -> bool:
    """Whether ``statement`` imports python-oracledb in a new interpreter."""
    code = f"import sys\n{statement}\nprint('oracledb' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    return done.stdout.strip() == "True"

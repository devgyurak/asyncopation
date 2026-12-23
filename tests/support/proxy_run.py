"""What every test run behind a connection proxy needs, whichever proxy it is (issue #89)."""

from __future__ import annotations

from contextlib import AbstractContextManager
from types import ModuleType

from harness.settings import PROXY


def _scenarios() -> ModuleType:
    if PROXY == "proxysql":
        from tests.support import proxysql

        return proxysql
    from tests.support import proxy

    return proxy


def hold_measurement_lock() -> AbstractContextManager[bool]:
    """Hold the proxy for a whole run; yields whether it was free."""
    return _scenarios().hold_measurement_lock()


def reset_proxy_state() -> None:
    """Undo what an aborted earlier run may have left on the proxy."""
    _scenarios().reset_proxy_state()


def release_proxy_servers() -> None:
    """Let go of the test database, so that it can be dropped."""
    _scenarios().release_proxy_servers()

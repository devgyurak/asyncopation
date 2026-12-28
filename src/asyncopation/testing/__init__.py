"""Layer 10 - public test utilities (async query capture, ``assert_num_queries``, tests that roll back).

``capture_queries()`` / ``assert_num_queries(n)`` capture the queries asyncopation runs in a task
tree, built on the ADR-0005 observers (``capture``). ``RecordingDriver`` is an ``AsyncDriver``
with queued results and a statement log, for unit tests of upper layers. ``rolled_back()`` and
``RollbackTestCase`` undo what a test wrote (ADR-0025). The latter and ``AsyncClient``, whose requests save their
sessions and logins there too (ADR-0026), import ``django.test``, so they are loaded on first access.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from asyncopation.drivers.base import Capabilities, ExecResult
from asyncopation.testing.capture import (
    CapturedQuery,
    QueryCapture,
    assert_num_queries,
    capture_queries,
)
from asyncopation.testing.recording import (
    NoQueuedResult,
    RecordingConnection,
    RecordingDriver,
    Statement,
)
from asyncopation.testing.rollback import rolled_back

if TYPE_CHECKING:
    from asyncopation.testing.cases import RollbackTestCase
    from asyncopation.testing.client import AsyncClient

__all__ = [
    "AsyncClient",
    "Capabilities",
    "CapturedQuery",
    "ExecResult",
    "NoQueuedResult",
    "QueryCapture",
    "RecordingConnection",
    "RecordingDriver",
    "RollbackTestCase",
    "Statement",
    "assert_num_queries",
    "capture_queries",
    "rolled_back",
]


if not TYPE_CHECKING:  # a module-level __getattr__ would make every missing name type-check

    def __getattr__(name: str) -> Any:
        if name == "AsyncClient":
            from asyncopation.testing.client import AsyncClient

            return AsyncClient
        if name == "RollbackTestCase":
            from asyncopation.testing.cases import RollbackTestCase

            return RollbackTestCase
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

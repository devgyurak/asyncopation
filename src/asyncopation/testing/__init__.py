"""Layer 8 - public test utilities (async query capture, ``assert_num_queries``).

``capture_queries()`` / ``assert_num_queries(n)`` capture the queries asyncopation runs in a task
tree, built on the ADR-0005 observers (``capture``). ``RecordingDriver`` is an ``AsyncDriver``
with queued results and a statement log, for unit tests of upper layers.
"""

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

__all__ = [
    "Capabilities",
    "CapturedQuery",
    "ExecResult",
    "NoQueuedResult",
    "QueryCapture",
    "RecordingConnection",
    "RecordingDriver",
    "Statement",
    "assert_num_queries",
    "capture_queries",
]

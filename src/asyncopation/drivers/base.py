"""Driver contract (ADR-0003): protocols and value types shared by every backend driver.

A driver behaves like Django's *sync* backend connection for the same alias - same values, same
``rowcount`` semantics, same session state - and raises ``django.db`` exceptions. SQL shape is
not a driver concern: it comes from the compile-only wrapper's ``features`` (ADR-0003 Decision 3).

Transaction contract. A borrowed connection is in autocommit mode. ``begin()`` leaves autocommit
and opens a transaction (lazily, so the configured isolation level applies); ``commit()`` /
``rollback()`` end it and return to autocommit. A connection returned to the pool inside a
transaction is rolled back first. Policy (pinning, broken transactions) belongs to the
``connection`` / ``transaction`` layers, not to drivers.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Protocol

type Params = Sequence[Any] | Mapping[str, Any] | None
"""SQL parameters exactly as Django's compiler produces them (``None`` = no parameters)."""


@dataclass(frozen=True)
class Capabilities:
    """Driver/runtime facts. Never SQL shape - that is the compile-only wrapper's ``features``."""

    server_version: tuple[int, ...]
    server_side_cursors: bool  # false under poolers / DISABLE_SERVER_SIDE_CURSORS
    atomic_execute_many: bool  # one failing parameter set leaves no rows behind
    # The connection's `rollback()` accepts streams that are still open, also while another task
    # is inside a stream's close, and ends the transaction without reading them (sent, or by
    # closing the connection) - while another task drains, without reading or writing anything,
    # so that close ends at once (with the driver's lost-connection error unless the stream's
    # body failed) - leaving every other open stream closable with no I/O and no error;
    # the pinned executor then passes the outermost ROLLBACK before it closes its streams
    # (ADR-0003 Decisions 2 and 5, ADR-0001 Decision 7).
    rollback_discards_open_streams: bool = False


@dataclass(frozen=True)
class ExecResult:
    """Outcome of a statement.

    ``rowcount`` follows Django's sync backend (``-1`` when the driver does not know). ``rows`` is
    ``None`` for statements that return no result set and a list of tuples otherwise
    (``RETURNING``, ``raw()``); ``columns`` has the names of its columns. ``lastrowid`` is ``None`` on
    backends that use ``RETURNING`` (PostgreSQL).
    """

    rowcount: int
    lastrowid: int | None = None
    rows: list[tuple[Any, ...]] | None = None
    columns: tuple[str, ...] | None = None


@dataclass(frozen=True)
class PoolStats:
    """What ``asyncopation.connection.pool_stats()`` gives (ADR-0004 Decision 6). Read the fields by name: later
    versions may add some at the end.

    ``in_use``: the connections that are not idle: lent, or being opened or checked. ``psycopg_pool`` replaces a
    discarded connection in the background, and it counts until the replacement is idle; the other pools
    forget it at once. Tests therefore wait for the pool to settle.

    ``idle``: the open connections that nobody has. One that the server closed counts until a task is about to get
    it; on MySQL, MariaDB and Oracle so does one that was idle for longer than ``max_idle``.

    ``waiting``: the tasks that asked for a connection and do not have it yet, also while one is being opened
    for them. With ``CONN_HEALTH_CHECKS`` PostgreSQL differs: a task does not count while its connection is
    checked, nor in the pause before the next try when checks fail. With ``kill_on_cancel`` a task also counts
    while the id of a new connection is read (MySQL and MariaDB).
    """

    in_use: int
    idle: int
    waiting: int


class AsyncDbConnection(Protocol):
    """One borrowed connection: at most one statement or stream in flight (ADR-0001). Three
    exceptions: on a driver that reports ``Capabilities.rollback_discards_open_streams``,
    ``rollback()`` may run while another task is inside a stream's close (ADR-0003 Decision 2),
    the pool's return of the connection may run while a close whose wait the pin exit gave up
    is still under way (ADR-0003 Decision 5 (e)), and ``discard()``."""

    async def fetch_all(self, sql: str, params: Params) -> list[tuple[Any, ...]]: ...

    async def execute(self, sql: str, params: Params) -> ExecResult: ...

    async def execute_many(self, sql: str, batch: Sequence[Params]) -> ExecResult: ...

    def stream(
        self, sql: str, params: Params, chunk: int
    ) -> AbstractAsyncContextManager[AsyncIterator[list[tuple[Any, ...]]]]:
        """Server-side cursor yielding lists of at most ``chunk`` rows; closed on exit."""
        ...

    async def begin(self) -> None: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...

    async def savepoint(self, sid: str) -> None: ...

    async def release_savepoint(self, sid: str) -> None: ...

    async def rollback_to_savepoint(self, sid: str) -> None: ...

    async def discard(self) -> None:
        """Close the connection. Any task of its loop may call this, also while another one has a statement under way,
        which then ends with an error of no promised class. Nothing more is sent. The server rolls back when it notices;
        until then the statement may run on there and keep its locks. The borrower still returns the connection, which
        frees its place in the pool. Does nothing on a closed or returned connection, and raises nothing but a cancel."""
        ...


class AsyncDriver(Protocol):
    """Pool owner for one ``(alias, event loop)`` (ADR-0004). Created without I/O."""

    @property
    def capabilities(self) -> Capabilities:
        """Available while the driver is open; raises ``RuntimeError`` before ``open()`` and after
        ``close()``."""
        ...

    async def open(self) -> None: ...

    async def close(self) -> None: ...

    def connection(self) -> AbstractAsyncContextManager[AsyncDbConnection]:
        """Borrow a connection; it is returned (or discarded when broken) on exit."""
        ...

    def is_disconnect(self, exc: BaseException) -> bool:
        """True when ``exc`` (raw or mapped) means the connection is gone for good."""
        ...


class SupportsPoolStats(Protocol):
    """Optional: drivers backed by a pool expose its counters for tests and metrics."""

    def pool_stats(self) -> PoolStats: ...


class SupportsServerData(Protocol):
    """Optional (ADR-0003 Decision 2, MySQL/MariaDB): the frozen server facts the driver read once
    in ``open()``, from which the engine's pure probe builds the compile wrapper's server info."""

    @property
    def server_data(self) -> object:
        """Available while the driver is open; raises ``RuntimeError`` before ``open()`` and after
        ``close()``, like ``capabilities``."""
        ...

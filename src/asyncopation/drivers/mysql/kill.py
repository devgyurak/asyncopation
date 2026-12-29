"""``ASYNCOPATION["kill_on_cancel"]``: end the server session of a connection that was dropped while
its statement may still run (ADR-0003 Decision 7, amended in PR #109).

asyncmy closes the socket of a cancelled statement and the server goes on with it. When the option is
on, the borrow of a closed connection queues its session here, and one worker task (started by the
driver's ``open()``, awaited by its ``close()``) sends ``KILL CONNECTION`` on one connection of its own,
outside the pool. Queueing is synchronous, so a cancelled task awaits nothing more.

A thread id means something on one server between two of its starts only, so each pooled connection's
id is read together with the identity of its server, and a KILL is sent only to the same one.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import weakref
from dataclasses import dataclass
from typing import Any

import asyncmy

from asyncopation.drivers import passwords
from asyncopation.drivers.mysql.errors import keeps_connection
from asyncopation.drivers.mysql.settings import MySQLConfig

logger = logging.getLogger("asyncopation.drivers.mysql")

_KILL_TIMEOUT = 5.0  # seconds for one attempt: connecting, reading the identity and the KILL
_NO_SUCH_THREAD = 1094

# `Uptime` is the statement's start minus the server's, both in whole seconds, and `UNIX_TIMESTAMP()` is the
# statement's start: the difference is the second the server started, the same in every session.
_STARTED = "UNIX_TIMESTAMP() - VARIABLE_VALUE"
_MYSQL_SESSION_SQL = (
    f"SELECT CONNECTION_ID(), @@server_uuid, {_STARTED} FROM performance_schema.global_status "
    "WHERE VARIABLE_NAME = 'Uptime'"
)
_MARIADB_SESSION_SQL = (
    f"SELECT CONNECTION_ID(), CONCAT_WS(':', @@hostname, @@port, @@server_id), {_STARTED} "
    "FROM information_schema.GLOBAL_STATUS WHERE VARIABLE_NAME = 'UPTIME'"
)


@dataclass(frozen=True, slots=True)
class Session:
    """One server session: its ``CONNECTION_ID()`` and the server that gave it."""

    id: int
    server: str
    started: int
    """The second the server started; thread ids are reused after a restart."""

    def shares_server_with(self, other: Session) -> bool:
        return (self.server, self.started) == (other.server, other.started)


class _Unidentified(Exception):
    """The server answered the identity query with something else than a session."""


class Killer:
    """The KILL side of one driver. Construction does no I/O; every method runs in the driver's loop."""

    def __init__(
        self,
        config: MySQLConfig,
        *,
        is_mariadb: bool,
        password: passwords.PasswordFunction | None = None,
    ) -> None:
        self._config = config
        self._password = password
        self._session_sql = _MARIADB_SESSION_SQL if is_mariadb else _MYSQL_SESSION_SQL
        # Per pooled connection; None when it could not be read (not tried again).
        self._sessions: weakref.WeakKeyDictionary[Any, Session | None] = weakref.WeakKeyDictionary()
        self._queue: asyncio.Queue[Session] = asyncio.Queue(config.pool_kwargs["maxsize"])
        self._pending: list[Session] = []  # queued, or being killed
        self._enabled = True
        self._raw: Any = None  # the worker's own connection, opened by the first KILL
        self._own: Session | None = None
        self._worker: asyncio.Task[None] | None = None

    def start(self) -> None:
        # An empty context: a lazy open() runs in a request's task, whose variables the worker must
        # not keep alive.
        self._worker = asyncio.get_running_loop().create_task(
            self._run(),
            name=f"asyncopation-kill-{self._config.alias}",
            context=contextvars.Context(),
        )

    # ------------------------------------------------------------------ the pooled connections
    def knows(self, raw: Any) -> bool:
        """Whether nothing is left to read on ``raw``."""
        return not self._enabled or raw in self._sessions

    async def learn(self, raw: Any) -> None:
        """Read the session of ``raw``, once per physical connection. A failure is logged and leaves
        the connection without a KILL; it is closed unless the server's answer was read to its end."""
        try:
            session = await _read_session(raw, self._session_sql)
        except Exception as exc:
            logger.warning(
                "asyncopation: cannot identify a session of %r, so kill_on_cancel does not cover it: %r",
                self._config.alias,
                exc,
            )
            self._sessions[raw] = None
            if not isinstance(exc, _Unidentified) and not keeps_connection(raw, exc):
                raw.close()
            return
        if self._is_direct(raw, session):
            self._sessions[raw] = session

    def _is_direct(self, raw: Any, session: Session) -> bool:
        """Whether the id of the handshake is the session's. Otherwise something else answered the
        handshake (or, on MariaDB, the id outgrew its 32 bits there) and the id may belong to another
        session by the time it is killed: the option is turned off."""
        if session.id == raw.thread_id():
            return True
        self._enabled = False
        logger.warning(
            "asyncopation: kill_on_cancel is off for %r: CONNECTION_ID() is %s but the handshake"
            " said %s, as behind a proxy",
            self._config.alias,
            session.id,
            raw.thread_id(),
        )
        return False

    def connected(self) -> list[Any]:
        """The known connections that are open."""
        return [raw for raw in list(self._sessions) if raw.connected]

    def request(self, raw: Any) -> bool:
        """Queue the KILL of the session of ``raw``, a connection already closed on this side; False
        when none will be sent."""
        session = self._sessions.pop(raw, None)
        if session is None or not self._enabled or self._worker is None or self._worker.done():
            return False
        try:
            self._queue.put_nowait(session)
        except asyncio.QueueFull:
            logger.warning(
                "asyncopation: too many dropped connections of %r wait for a KILL; session %s is left"
                " to end by itself",
                self._config.alias,
                session.id,
            )
            return False
        self._pending.append(session)
        return True

    # ------------------------------------------------------------------ the worker
    async def _run(self) -> None:
        try:
            while True:
                session = await self._queue.get()
                try:
                    await self._kill(session)
                finally:
                    self._pending.remove(session)
                    self._queue.task_done()
        finally:
            self._drop_connection()

    async def _kill(self, session: Session) -> None:
        """``KILL CONNECTION``; tried a second time when the first try used a connection opened for an
        earlier KILL, which the server or the network may have dropped since."""
        reused = self._raw is not None
        problem = await self._try_kill(session)
        if problem is not None and reused and self._raw is None and self._enabled:
            problem = await self._try_kill(session)
        if problem is not None:
            logger.warning(
                "asyncopation: session %s of %r was not killed: %s",
                session.id,
                self._config.alias,
                problem,
            )

    async def _try_kill(self, session: Session) -> str | None:
        """What went wrong. The worker's connection is kept only when the server answered on it and it
        is on the session's server."""
        try:
            async with asyncio.timeout(_KILL_TIMEOUT):
                own = self._own
                if own is None and self._enabled:
                    own = await self._connect()
                if own is None or not self._enabled:  # turned off before, or by this connection
                    self._drop_connection()
                    return "the option was turned off"
                if not own.shares_server_with(session):
                    self._drop_connection()
                    return "the connection for the KILL reached another server, or it restarted"
                await self._raw.query(f"KILL CONNECTION {session.id}")
        except TimeoutError:
            self._drop_connection()
            return f"no answer within {_KILL_TIMEOUT} s"
        except Exception as exc:
            from_password = isinstance(exc, passwords.PasswordCallError)
            if not from_password and exc.args and exc.args[0] == _NO_SUCH_THREAD:
                logger.debug(
                    "asyncopation: session %s of %r had ended", session.id, self._config.alias
                )
                return None
            if self._raw is None or not keeps_connection(self._raw, exc):
                self._drop_connection()
            return repr(exc)
        logger.debug("asyncopation: killed session %s of %r", session.id, self._config.alias)
        return None

    async def _connect(self) -> Session:
        kwargs = {**self._config.conn_kwargs, "init_command": None}
        if self._password is not None:
            kwargs["password_creator"] = self._password
        raw = await asyncmy.connect(**kwargs)
        try:
            own = await _read_session(raw, self._session_sql)
        except BaseException:
            raw.close()
            raise
        self._raw, self._own = raw, own
        self._is_direct(raw, own)
        return own

    def _drop_connection(self) -> None:
        """Close the worker's connection without waiting (also while the loop shuts down)."""
        raw, self._raw, self._own = self._raw, None, None
        if raw is not None:
            with contextlib.suppress(Exception):
                raw.close()

    async def _quit(self) -> None:
        """End the idle worker's connection with ``COM_QUIT``, so the server counts no aborted client."""
        if self._raw is not None:
            with contextlib.suppress(Exception):
                await self._raw.ensure_closed()

    async def close(self, limit: float) -> None:
        """Give the queued KILLs ``limit`` seconds, then end the worker."""
        worker, self._worker = self._worker, None
        if worker is None:
            return
        try:
            if not worker.done():
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(limit):
                        await self._queue.join()
                        await self._quit()
        finally:
            if self._pending:
                logger.warning(
                    "asyncopation: %r was closed before these sessions were killed: %s",
                    self._config.alias,
                    ", ".join(str(session.id) for session in self._pending),
                )
            worker.cancel()
            await asyncio.wait([worker])


async def _read_session(raw: Any, sql: str) -> Session:
    async with raw.cursor() as cursor:
        await cursor.execute(sql)
        row = await cursor.fetchone()
    try:
        thread_id, server, started = row
        return Session(int(thread_id), str(server), int(started))
    except (TypeError, ValueError):
        raise _Unidentified(f"the server answered {row!r}") from None

"""The pool of the Oracle driver (ADR-0024 Decision 6).

python-oracledb's own cannot drop a connection at once, which a cancel needs. This one is a list of idle connections, the last
returned lent first, and turns in the order of asking. A borrow opens a connection when none is idle. No background task.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import oracledb
from django.db import OperationalError

from asyncopation.drivers import passwords
from asyncopation.drivers.base import PoolStats
from asyncopation.drivers.oracle.errors import raise_translated
from asyncopation.drivers.oracle.session import Calls, Session
from asyncopation.drivers.oracle.settings import OracleConfig

_CLOSE_TIMEOUT = 5.0  # seconds a close waits for borrowed connections before terminating them


class Pool:
    """Created in the running loop. ``connect`` opens a connection and sets its session up."""

    def __init__(
        self, config: OracleConfig, calls: Calls, connect: Callable[[], Awaitable[Session]]
    ) -> None:
        self._config = config
        self._calls = calls
        self._connect = connect
        self._idle: list[Session] = []
        self._borrowed: set[Session] = set()
        self._turns = asyncio.Semaphore(config.max_size)
        self._waiting = 0
        self._taking = 0  # borrows with a turn that open or check a connection
        self._closed = False
        self._empty = (
            asyncio.Event()
        )  # set when the last borrowed connection is back after `close()`

    def stats(self) -> PoolStats:
        return PoolStats(
            in_use=len(self._borrowed) + self._taking, idle=len(self._idle), waiting=self._waiting
        )

    def add(self, session: Session) -> None:
        """An idle connection."""
        session.idle_since = asyncio.get_running_loop().time()
        self._idle.append(session)

    async def acquire(self) -> Session:
        config = self._config
        if config.max_waiting and self._waiting >= config.max_waiting:
            raise OperationalError(
                f"too many acquires waiting for a connection of {config.alias!r} (max_waiting={config.max_waiting})"
            )
        self._waiting += 1
        if config.password_function is not None:
            passwords.take_password_timeout_error()
        deadline = asyncio.timeout(config.acquire_timeout)
        original: BaseException | None = None
        session: Session | None = None
        try:
            async with deadline:
                await (
                    self._turns.acquire()
                )  # gives the turn back itself when the wait is interrupted
                self._taking += 1
                try:
                    session = await self._take()
                except BaseException:
                    self._turns.release()
                    raise
                finally:
                    self._taking -= 1
                # No `await` from here on: a cancel cannot come between taking the connection and handing it over.
                self._borrowed.add(session)
        except TimeoutError as exc:
            if deadline.expired():
                cause = (
                    passwords.take_password_timeout_error()
                    if config.password_function is not None
                    else None
                )
                try:
                    if cause is None:
                        raise OperationalError(
                            f"timed out after {config.acquire_timeout}s waiting for a connection "
                            f"of {config.alias!r}"
                        ) from exc
                    raise OperationalError(
                        f"timed out after {config.acquire_timeout}s waiting for a connection of "
                        f"{config.alias!r}"
                    ) from cause
                finally:
                    del cause, exc
            raise
        except Exception as exc:
            original = passwords.password_error(exc)
            if original is None:
                raise_translated(exc)
        finally:
            self._waiting -= 1
        if original is not None:
            try:
                passwords.raise_password_error(original)
            finally:
                del original
        assert session is not None
        return session

    async def _take(self) -> Session:
        config = self._config
        while not self._closed and self._idle:
            session = self._idle.pop()
            if asyncio.get_running_loop().time() - session.idle_since > config.max_idle:
                session.terminate()  # those below it have been idle for longer
                continue
            if not session.raw.is_healthy():
                session.terminate()
                continue
            if config.health_checks and not await self._answers(session):
                continue
            self._check_open(session)
            return session
        self._check_open()
        session = await self._connect()
        self._check_open(session)
        return session

    def _check_open(self, session: Session | None = None) -> None:
        """Raises when the pool was closed, also while ``session`` was opened or pinged, which ``close()`` does not know."""
        if self._closed:
            if session is not None:
                session.terminate()
            raise OperationalError(f"the connection pool of {self._config.alias!r} is closed")

    @staticmethod
    async def _answers(session: Session) -> bool:
        try:
            await session.run(session.raw.ping())
        except BaseException as exc:
            session.terminate()
            if isinstance(exc, oracledb.Error):
                return False  # a dead idle connection: try another
            raise
        return True

    async def release(self, session: Session) -> None:
        """Take ``session`` back; one that is closed, or whose rollback fails, is forgotten."""
        try:
            await session.reset()
        finally:
            self._borrowed.discard(session)
            if session.connected and not self._closed:
                self.add(session)
            else:
                session.terminate()
            self._turns.release()  # after the pool has the connection back
            if self._closed and not self._borrowed:
                self._empty.set()

    async def close(self) -> None:
        """Refuse new borrows, wait for the borrowed connections, and close all of them."""
        self._closed = True
        # A borrow that waits for a turn raises "the pool is closed" now, and passes this one on. It is one turn too
        # many, which is safe because `_take()` lends nothing any more.
        self._turns.release()
        idle, self._idle = self._idle, []
        try:
            if self._borrowed:
                try:
                    async with asyncio.timeout(_CLOSE_TIMEOUT):
                        await self._empty.wait()
                except TimeoutError:
                    pass
            for session in idle:
                await session.close()
        finally:
            for session in (*idle, *self._borrowed):
                session.terminate()
        await self._calls.wait(_CLOSE_TIMEOUT)

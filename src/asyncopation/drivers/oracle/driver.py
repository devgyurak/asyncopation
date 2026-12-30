"""python-oracledb driver: opening, session setup and borrowing (ADR-0024)."""

from __future__ import annotations

import asyncio
import functools
from dataclasses import dataclass
from typing import Any

import oracledb
from django.db import OperationalError

from asyncopation._django.oracle_params import LIKE_TEST_SQL, ServerFeatures
from asyncopation.drivers import passwords
from asyncopation.drivers.base import Capabilities, PoolStats
from asyncopation.drivers.errors import clear_library_frames
from asyncopation.drivers.oracle.connection import OracleConnection
from asyncopation.drivers.oracle.cursor import Cursor
from asyncopation.drivers.oracle.errors import is_disconnect, raise_translated
from asyncopation.drivers.oracle.pool import Pool
from asyncopation.drivers.oracle.session import Calls, Session
from asyncopation.drivers.oracle.settings import OracleConfig, build_config, check_library

_STATEMENT_CACHE_SIZE = 20  # as Django sets it


@dataclass(frozen=True, slots=True)
class OracleServerData:
    """What Django's backend asks a new connection before it can write SQL (``SupportsServerData``)."""

    version: tuple[int, ...]
    uses_likec: bool


class OracleDriver:
    """``AsyncDriver`` for Oracle. Construction does no I/O and creates no asyncio objects."""

    def __init__(self, config: OracleConfig) -> None:
        self._config = config
        self._calls = Calls()
        self._pool: Pool | None = None
        self._features = ServerFeatures(supports_boolean_expr_in_select_clause=False)
        self._server_data: OracleServerData | None = None
        self._password: passwords.PasswordFunction | None = None  # of the pool, while open

    @classmethod
    def from_settings(
        cls, alias: str, settings_dict: dict[str, Any], *, use_tz: bool
    ) -> OracleDriver:
        """Build from a ``DATABASES`` entry plus ``settings.USE_TZ``."""
        return cls(build_config(alias, settings_dict, use_tz=use_tz))

    @property
    def server_data(self) -> OracleServerData:
        if self._server_data is None:
            raise RuntimeError("OracleDriver is not open: server data is known after open()")
        return self._server_data

    @property
    def capabilities(self) -> Capabilities:
        if self._server_data is None:
            raise RuntimeError("OracleDriver is not open: capabilities are known after open()")
        return Capabilities(
            server_version=self._server_data.version,
            server_side_cursors=True,  # every cursor reads its rows in batches
            atomic_execute_many=False,  # inside a transaction, an error leaves the rows before it
            rollback_discards_open_streams=False,  # closing one sends nothing, so it is closed first
        )

    async def open(self) -> None:
        """Open the pool. Callers serialize ``open()`` (ADR-0004). The first connection tells wrong credentials at once,
        and answers what the compile-only wrapper has to know; it stays in the pool, with ``min_size`` in all."""
        if self._pool is not None:
            return
        check_library()  # again: the project may have switched to Thick mode since
        config = self._config
        password = (
            None
            if config.password_function is None
            else passwords.PasswordFunction(
                config.alias, config.password_function, config.acquire_timeout, remember=False
            )
        )
        connect = functools.partial(self._connect, password)
        pool = Pool(config, self._calls, connect)
        opened: list[Session] = []
        # For all of them together. python-oracledb has no limit of its own: it ignores `tcp_connect_timeout` with asyncio.
        deadline = asyncio.timeout(config.acquire_timeout)
        original: BaseException | None = None
        first: Session | None = None
        version: tuple[int, ...] = ()
        data: OracleServerData | None = None
        try:
            async with deadline:
                first = await connect()
                opened.append(first)
                version = tuple(int(part) for part in first.raw.version.split("."))
                data = OracleServerData(version, uses_likec=await self._uses_likec(first))
                for _ in range(1, config.min_size):
                    opened.append(await connect())
        except BaseException as exc:
            for session in opened:
                session.terminate()
            if isinstance(exc, TimeoutError) and deadline.expired():
                cause = passwords.interrupted_call(exc)
                try:
                    if cause is None:
                        raise OperationalError(
                            f"timed out after {config.acquire_timeout}s opening the connections "
                            f"of {config.alias!r}"
                        ) from exc
                    raise OperationalError(
                        f"timed out after {config.acquire_timeout}s opening the connections of "
                        f"{config.alias!r}"
                    ) from cause
                finally:
                    del cause, exc
            if isinstance(exc, Exception):
                original = passwords.password_error(exc)
                if original is None:
                    raise_translated(exc)
            else:
                raise
        if original is not None:
            try:
                passwords.raise_password_error(original)
            finally:
                del original
        assert first is not None
        assert data is not None
        if not config.min_size:
            await first.close()
            opened.clear()
        for session in opened:
            pool.add(session)
        self._features = ServerFeatures(supports_boolean_expr_in_select_clause=version >= (23,))
        self._server_data = data
        self._pool = pool
        self._password = password

    async def close(self) -> None:
        pool, self._pool = self._pool, None
        self._server_data = None  # known only while open
        password, self._password = self._password, None
        if password is not None:
            password.stop()
        if pool is not None:
            await pool.close()

    def connection(self) -> _Borrow:
        """Borrow a connection (``async with``); it goes back to the pool on exit."""
        if self._pool is None:
            raise RuntimeError("OracleDriver is not open")
        return _Borrow(self._pool, self._features)

    def is_disconnect(self, exc: BaseException) -> bool:
        return is_disconnect(exc)

    def pool_stats(self) -> PoolStats:
        """Read-only pool counters (zeros when closed). ``waiting`` counts acquires in progress."""
        return PoolStats(0, 0, 0) if self._pool is None else self._pool.stats()

    async def _connect(self, password: passwords.PasswordFunction | None) -> Session:
        """A new connection with Django's session settings."""
        session = Session(await self._login(password), self._calls)
        try:
            session.raw.autocommit = True
            session.raw.stmtcachesize = _STATEMENT_CACHE_SIZE
            with Cursor(session.raw, self._features) as cursor:  # ty: ignore[too-many-positional-arguments]
                for sql in self._config.session_sql:
                    await session.run(cursor.cursor.execute(sql))
        except BaseException:
            session.terminate()
            raise
        return session

    async def _login(self, password: passwords.PasswordFunction | None) -> oracledb.AsyncConnection:
        """``connect_async()``. The arguments, with the password, are in no local variable here, and an error gives up
        those of python-oracledb's frames: an error report of Django shows the variables of every frame."""
        config = self._config
        try:
            if password is None:
                return await oracledb.connect_async(**config.conn_kwargs)
            return await oracledb.connect_async(
                **{**config.conn_kwargs, "password": await password()}
            )
        except BaseException as exc:
            clear_library_frames(exc, "oracledb")
            raise

    async def _uses_likec(self, session: Session) -> bool:
        """Whether the server refuses Django's ``LIKE``, so that pattern lookups need ``LIKEC``."""
        with Cursor(session.raw, self._features) as cursor:  # ty: ignore[too-many-positional-arguments]
            sql, params = cursor.prepared(LIKE_TEST_SQL, ["X"])
            try:
                await session.run(cursor.cursor.execute(sql, params))
            except oracledb.DatabaseError as exc:
                if is_disconnect(exc):
                    raise
                return True
        return False


class _Borrow:
    """``async with driver.connection()``: a class, not a generator, because this is the hot path."""

    __slots__ = ("_connection", "_features", "_pool", "_session")

    def __init__(self, pool: Pool, features: ServerFeatures) -> None:
        self._pool = pool
        self._features = features

    async def __aenter__(self) -> OracleConnection:
        self._session = await self._pool.acquire()
        self._connection = OracleConnection(self._session, self._features)
        return self._connection

    async def __aexit__(self, *exc_info: object) -> None:
        self._connection.release()
        await self._pool.release(self._session)

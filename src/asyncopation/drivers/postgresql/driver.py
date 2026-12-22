"""psycopg3 driver: pool lifecycle, per-connection session setup and borrowing (ADR-0003/0004)."""

from __future__ import annotations

import traceback
from typing import Any, NoReturn

import psycopg
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from asyncopation.drivers.base import Capabilities, PoolStats
from asyncopation.drivers.errors import raise_mapped
from asyncopation.drivers.postgresql import contrib_types
from asyncopation.drivers.postgresql.connection import PostgresConnection
from asyncopation.drivers.postgresql.contrib_types import ContribTypes
from asyncopation.drivers.postgresql.errors import is_disconnect
from asyncopation.drivers.postgresql.settings import PostgresConfig, build_config


class PostgresDriver:
    """``AsyncDriver`` for PostgreSQL. Construction does no I/O and creates no asyncio objects."""

    def __init__(self, config: PostgresConfig) -> None:
        self._config = config
        self._pool: AsyncConnectionPool | None = None
        self._capabilities: Capabilities | None = None

    @classmethod
    def from_settings(
        cls,
        alias: str,
        settings_dict: dict[str, Any],
        *,
        use_tz: bool,
        time_zone: str,
        register_contrib_types: bool = False,
    ) -> PostgresDriver:
        """Build from a ``DATABASES`` entry plus ``settings.USE_TZ`` / ``settings.TIME_ZONE``.

        Call it from the configure phase (``AppConfig.ready()``, ADR-0004), never from inside the
        running event loop: resolving a time zone name reads the tz database from disk
        (``zoneinfo``), which is blocking I/O. ``register_contrib_types`` says whether
        ``django.contrib.postgres`` is installed (hstore/citext handlers, ADR-0003); a direct
        caller opts in, the lifecycle wiring reads it from the app registry.
        """
        return cls(
            build_config(
                alias,
                settings_dict,
                use_tz=use_tz,
                time_zone=time_zone,
                register_contrib_types=register_contrib_types,
            )
        )

    @property
    def capabilities(self) -> Capabilities:
        if self._capabilities is None:
            raise RuntimeError("PostgresDriver is not open: capabilities are known after open()")
        return self._capabilities

    async def open(self) -> None:
        """Open the pool. Callers serialize ``open()`` (ADR-0004).

        A first, direct connection (configured like every pooled one) makes bad credentials, an
        unknown database or an invalid ``assume_role`` fail at once with the same ``django.db``
        exception Django's sync backend raises - psycopg_pool would only retry in the background
        and report a ``PoolTimeout`` after its timeout. It also yields the server version without
        a query. With ``django.contrib.postgres`` installed it also reads the hstore/citext type
        OIDs there (two catalog queries, once per ``open()``) and every connection registers its
        handlers from them without further I/O (ADR-0003 Decision 2). Nothing is left open when
        this raises.
        """
        if self._pool is not None:
            return
        config = self._config
        # Constructing the pool first validates its sizes (psycopg_pool raises ``ValueError`` for
        # min_size > max_size) before any connection is made; nothing runs until it is opened.
        # One immutable value per open(): filled once by the probe, read by this pool's configure
        # step only, so an overlapping close()/open() never shares or clears it.
        contrib: list[ContribTypes] = []
        pool = AsyncConnectionPool(
            "",
            kwargs=config.conn_kwargs,
            configure=lambda raw: self._configure_pooled(raw, contrib),
            name=config.alias,
            open=False,
            **config.pool_kwargs,
        )
        server_version = await self._probe(contrib)
        try:
            await pool.open(wait=True)
        except Exception as exc:
            await pool.close()
            raise_mapped(exc, psycopg)
        except BaseException:
            await pool.close()
            raise
        self._pool = pool
        self._capabilities = Capabilities(
            server_version=server_version,
            server_side_cursors=config.server_side_cursors,
            # psycopg runs executemany in one pipeline sync (all or nothing); without pipeline
            # support it falls back to one statement per parameter set.
            atomic_execute_many=psycopg.AsyncPipeline.is_supported(),
        )

    async def close(self) -> None:
        pool, self._pool = self._pool, None
        self._capabilities = None  # known only while open
        if pool is not None:
            await pool.close()

    def connection(self) -> _Borrow:
        """Borrow a connection (``async with``); it goes back to the pool on exit."""
        pool = self._pool
        if pool is None:
            raise RuntimeError("PostgresDriver is not open")
        return _Borrow(pool, self._config)

    def is_disconnect(self, exc: BaseException) -> bool:
        return is_disconnect(exc)

    def pool_stats(self) -> PoolStats:
        """Read-only pool counters (zeros when closed)."""
        if self._pool is None:
            return PoolStats(0, 0, 0)
        stats = self._pool.get_stats()
        size, available = stats["pool_size"], stats["pool_available"]
        return PoolStats(in_use=size - available, idle=available, waiting=stats["requests_waiting"])

    async def _probe(self, contrib: list[ContribTypes]) -> tuple[int, ...]:
        """First, direct connection: configured like a pooled one; yields the server version and,
        with ``register_contrib_types``, appends the type OIDs to ``contrib``."""
        try:
            connection_class = (
                self._config.pool_kwargs.get("connection_class") or psycopg.AsyncConnection
            )
            raw = await connection_class.connect(**self._config.conn_kwargs)
            try:
                await self._configure_session(raw)
                if self._config.register_contrib_types:
                    # After SET ROLE, as in Django, where the handlers register on the configured
                    # connection. Registering on the (about to close) probe connection too keeps
                    # it identical to pool members, and a registration error fails open() at once.
                    contrib.append(await contrib_types.fetch_contrib_oids(raw))
                    contrib_types.register_contrib_types(raw, contrib[0])
                return divmod(raw.info.server_version, 10000)
            finally:
                await raw.close()
        except Exception as exc:
            _raise_connect_error(exc)

    async def _configure_pooled(
        self, raw: psycopg.AsyncConnection, contrib: list[ContribTypes]
    ) -> None:
        """Pool ``configure`` hook: session setup, then the (sync, I/O free) type registration."""
        await self._configure_session(raw)
        if self._config.register_contrib_types:
            # Invariant, unreachable through open(): the probe fills `contrib` before the pool
            # opens. Never skip silently (hstore would read back as str).
            if not contrib:
                raise RuntimeError("contrib.postgres type OIDs are unknown: the probe did not run")
            contrib_types.register_contrib_types(raw, contrib[0])

    async def _configure_session(self, raw: psycopg.AsyncConnection) -> None:
        """Per physical connection; port of Django's ``get_new_connection`` + ``_configure_*``."""
        # Ported from django/db/backends/postgresql/base.py::_configure_timezone,
        # _configure_role and get_new_connection @ 6.1.3
        # Ported from django/db/backends/postgresql/operations.py::compose_sql @ 6.1.3
        # Changes: awaited calls; the connection is in autocommit mode so nothing is committed.
        config = self._config
        if config.isolation_level is not None:
            await raw.set_isolation_level(config.isolation_level)
        if config.timezone_name and config.timezone_name != raw.info.parameter_status("TimeZone"):
            await raw.execute("SELECT set_config('TimeZone', %s, false)", [config.timezone_name])
        if config.assume_role:
            sql = psycopg.AsyncClientCursor(raw).mogrify("SET ROLE %s", [config.assume_role])
            await raw.execute(sql)  # ty: ignore[no-matching-overload]


def _raise_connect_error(exc: BaseException) -> NoReturn:
    """``raise_mapped`` for an error of psycopg's ``connect()`` or of ``getconn()``, called by the
    ``except`` clause that caught it. The library keeps these errors, and through their tracebacks
    the caller's frames (see ``raise_as``), in two places:

    - locals of its own frames (``connect()``: the error of every attempt). They are finished and
      are cleared here, with the session setup's frames (Python 3.12 also closes a generator
      suspended in one of them; psycopg's connect path has none);
    - the pool's queue: a waiter that timed out stays there, with the timeout that ``getconn()``
      replaced (``from None``), until a connection returned or added to the pool reaches it, or the
      pool closes. No report shows that error; it gives up its traceback, and its context in case
      a version of the pool sets one (3.3 raises it with none).
    """
    try:
        if exc.__traceback__ is not None:
            traceback.clear_frames(exc.__traceback__.tb_next)  # below the caller's
        if exc.__suppress_context__ and isinstance(exc.__context__, PoolTimeout):
            exc.__context__.__traceback__ = exc.__context__.__context__ = None
        raise_mapped(exc, psycopg)
    finally:
        del exc


class _Borrow:
    """``async with driver.connection()``: a class (not a generator context manager) because this
    is the hot path. Uses ``getconn``/``putconn`` so psycopg's commit-on-exit never runs."""

    __slots__ = ("_config", "_connection", "_pool", "_raw")

    def __init__(self, pool: AsyncConnectionPool, config: PostgresConfig) -> None:
        self._pool = pool
        self._config = config

    async def __aenter__(self) -> PostgresConnection:
        try:
            raw = await self._pool.getconn()
        except Exception as exc:  # PoolTimeout -> OperationalError (ADR-0001 Decision 8)
            _raise_connect_error(exc)
        self._raw = raw
        self._connection = PostgresConnection(
            raw,
            server_side_binding=self._config.server_side_binding,
            server_side_cursors=self._config.server_side_cursors,
        )
        return self._connection

    async def __aexit__(self, *exc_info: object) -> None:
        connection = self._connection
        try:
            await connection.reset()
        finally:
            connection.release()
            await self._pool.putconn(self._raw)

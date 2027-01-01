"""asyncmy driver: pool lifecycle, per-connection session setup and borrowing (ADR-0003/0004)."""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from typing import Any, NoReturn

import asyncmy
import asyncmy.connection
from django.db import OperationalError

from asyncopation._django.mysql import MYSQL_SERVER_DATA_SQL
from asyncopation.drivers import passwords
from asyncopation.drivers.base import Capabilities, PoolStats
from asyncopation.drivers.errors import clear_library_frames
from asyncopation.drivers.mysql.connection import MySQLConnection
from asyncopation.drivers.mysql.errors import is_disconnect, raise_login_timeout, raise_translated
from asyncopation.drivers.mysql.kill import Killer
from asyncopation.drivers.mysql.server_data import MySQLServerData
from asyncopation.drivers.mysql.settings import MySQLConfig, build_config

_CLOSE_TIMEOUT = 5.0  # seconds a close waits for borrowed connections before terminating them
# A small margin lets asyncmy's own TCP and TLS connect_timeout deadlines fire first when they
# do (keeping their OperationalError 2003); this outer deadline bounds the phases asyncmy leaves
# unbounded.
_LOGIN_TIMEOUT_MARGIN = 0.05

logger = logging.getLogger("asyncopation.drivers.mysql")


class _LoginDeadline:
    """One connection attempt's ``connect_timeout``, from TCP through the session setup queries.

    The password function's own await is paused out of this deadline (ADR-0027 Decision 6): it
    keeps the pool ``timeout`` as its only limit. A caller's cancellation or enclosing
    ``asyncio.timeout`` is not its own and propagates unchanged. An invalid ``connect_timeout``
    leaves the deadline off so asyncmy reports its own configuration error.
    """

    __slots__ = ("_entered", "_timeout")

    def __init__(self, limit: Any) -> None:
        if isinstance(limit, bool):
            raise ValueError("connect_timeout should be >0 and <=31536000")
        valid = isinstance(limit, (int, float)) and 0 < limit <= 31536000
        self._timeout: asyncio.Timeout | None = (
            asyncio.timeout(limit + _LOGIN_TIMEOUT_MARGIN) if valid else None
        )
        self._entered = False

    async def __aenter__(self) -> _LoginDeadline:
        if self._timeout is not None:
            await self._timeout.__aenter__()
        self._entered = True
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> bool | None:
        try:
            if self._timeout is None:
                return None
            return await self._timeout.__aexit__(exc_type, exc_val, exc_tb)
        finally:
            self._entered = False

    def expired(self) -> bool:
        return self._timeout is not None and self._timeout.expired()

    def pause(self) -> float | None:
        """Stop the timer while the password function runs; its remaining seconds, or None."""
        timeout = self._timeout
        if timeout is None or not self._entered:
            return None
        when = timeout.when()
        if when is None:
            return None
        remaining = when - asyncio.get_running_loop().time()
        timeout.reschedule(None)
        return max(remaining, 0.0)

    def resume(self, remaining: float | None) -> None:
        if remaining is not None and self._timeout is not None and self._entered:
            self._timeout.reschedule(asyncio.get_running_loop().time() + remaining)


class _LoginPassword:
    """The project's password function as asyncmy calls it during one login of ``open()``.

    It pauses `deadline` during the call, so a slow function does not consume the connection's
    ``connect_timeout``. A fresh adapter is used for each connection attempt; later borrows call
    the original ``PasswordFunction`` directly.
    """

    __slots__ = ("_deadline", "_password")

    def __init__(self, password: passwords.PasswordFunction, deadline: _LoginDeadline) -> None:
        self._password = password
        self._deadline: _LoginDeadline | None = deadline

    async def __call__(self) -> str:
        deadline = self._deadline
        if deadline is None:
            return await self._password()
        remaining = deadline.pause()
        try:
            return await self._password()
        finally:
            deadline.resume(remaining)
            self._deadline = None


def _abort_connection(raw: Any, close: Any = None) -> None:
    """Close a connection at once: abort its transport instead of a TLS close_notify wait."""
    transport = getattr(raw, "_transport", None)
    abort = getattr(transport, "abort", None)
    if abort is not None:
        with suppress(Exception):
            abort()
    closer = raw.close if close is None else close
    closer()


async def _connect_raw(
    config: MySQLConfig,
    password: _LoginPassword | None,
    *,
    pooled: bool,
    sql_auto_is_null: bool = False,
    abort_until_done: bool = False,
) -> Any:
    """Open one asyncmy connection; a failed or cancelled login aborts its transport.

    A graceful ``Connection.close()`` of an established TLS connection sends close_notify and can
    wait 30 s for a silent server; the driver closes failed logins and a failed warm-up at once.
    The aborting ``close`` stays on the instance after ``connect()`` when ``abort_until_done`` is
    set (the probe keeps it through its ``SELECT``), and the caller removes it.
    """
    if pooled:
        raw = asyncmy.connection.Connection(
            **_with_password(config.pooled_kwargs(sql_auto_is_null=sql_auto_is_null), password)
        )
    else:
        raw = asyncmy.connection.Connection(**_with_password(config.conn_kwargs, password))
    original_close = raw.close

    def aborting_close() -> None:
        _abort_connection(raw, original_close)

    raw.close = aborting_close
    try:
        await raw.connect()
    except BaseException:
        _abort_connection(raw, original_close)
        raw.__dict__.pop("close", None)
        raise
    if not abort_until_done:
        raw.__dict__.pop("close", None)
    return raw


async def _connect_pool_member(
    config: MySQLConfig, password: _LoginPassword | None, *, sql_auto_is_null: bool
) -> Any:
    """One direct connection of the ``min_size`` warm-up (tests spy on this hook)."""
    return await _connect_raw(config, password, pooled=True, sql_auto_is_null=sql_auto_is_null)


class MySQLDriver:
    """``AsyncDriver`` for MySQL and MariaDB. Construction does no I/O and creates no asyncio
    objects (asyncmy's pool binds to the running loop when it is built, in ``open()``)."""

    def __init__(self, config: MySQLConfig) -> None:
        self._config = config
        self._pool: Any = None
        self._turns: Any = None  # an asyncio.Semaphore while open, see open()
        self._capabilities: Capabilities | None = None
        self._server_data: MySQLServerData | None = None
        self._waiting = 0
        self._killer: Killer | None = None  # with ASYNCOPATION["kill_on_cancel"], while open
        self._password: passwords.PasswordFunction | None = None  # of the pool, while open

    @classmethod
    def from_settings(
        cls, alias: str, settings_dict: dict[str, Any], *, use_tz: bool, time_zone: str
    ) -> MySQLDriver:
        """Build from a ``DATABASES`` entry plus ``settings.USE_TZ`` / ``settings.TIME_ZONE``.

        Call it from the configure phase, never from inside the running event loop.
        """
        return cls(build_config(alias, settings_dict, use_tz=use_tz, time_zone=time_zone))

    @property
    def capabilities(self) -> Capabilities:
        if self._capabilities is None:
            raise RuntimeError("MySQLDriver is not open: capabilities are known after open()")
        return self._capabilities

    @property
    def server_data(self) -> MySQLServerData:
        if self._server_data is None:
            raise RuntimeError("MySQLDriver is not open: server data is known after open()")
        return self._server_data

    async def open(self) -> None:
        """Open the pool. Callers serialize ``open()`` (ADR-0004).

        A first, direct connection - configured like a pooled one apart from the
        ``SET SQL_AUTO_IS_NULL`` assignment, which depends on the result, so the user's
        ``init_command`` and the isolation level apply - makes bad credentials or an unknown
        database fail at once with Django's exception. It runs Django's ``mysql_server_data``
        ``SELECT`` once; the result (frozen) and ``Capabilities`` come from it, and the pool's
        ``init_command`` depends on it (ADR-0003 Decision 2). A failing probe leaves nothing open.
        The pool is created empty and its initial connections are filled after creation, so a
        failing or cancelled initial connection closes the ones already opened.
        """
        if self._pool is not None:
            return
        config = self._config
        password = self._password_function()
        data = await self._probe(password)
        server_version = data.server_version  # parsed before any pool exists: it can raise
        original: BaseException | None = None
        pool: Any = None
        try:
            # The arguments, with the password, are in no local variable: an error report shows those.
            pool = await asyncmy.create_pool(
                **{**config.pool_kwargs, "minsize": 0},
                **_with_password(
                    config.pooled_kwargs(sql_auto_is_null=data.sql_auto_is_null), password
                ),
            )
            await _fill_pool(pool, config, password, sql_auto_is_null=data.sql_auto_is_null)
        except Exception as exc:
            clear_library_frames(exc, "asyncmy")
            if pool is not None:
                await _close_pool(pool)
            original = passwords.password_error(exc)
            if original is None:
                raise_translated(exc)
        except BaseException as exc:
            clear_library_frames(exc, "asyncmy")
            if pool is not None:
                await _close_pool(pool)
            raise
        if original is not None:
            if passwords.is_generated_timeout(original):
                try:
                    raise OperationalError(
                        f"timed out after {config.acquire_timeout}s opening the connections of "
                        f"{config.alias!r}"
                    ) from original
                finally:
                    del original
            try:
                passwords.raise_password_error(original)
            finally:
                del original
        self._pool = pool
        self._password = password
        # One turn per connection the pool may have, in the order of the requests. asyncmy's pool gives a returned
        # connection to whoever asks next, even when others have waited longer (#115). With a turn a borrow never
        # waits there for a returned connection: one is free, or there is room to open one. It can wait there while
        # another borrow opens a connection.
        self._turns = asyncio.Semaphore(config.pool_kwargs["maxsize"])
        if config.kill_on_cancel:
            self._killer = Killer(
                # A function of its own: it is needed until the last borrow has ended, after the pool's is stopped.
                config,
                is_mariadb=data.is_mariadb,
                password=self._password_function(),
            )
            self._killer.start()
        self._server_data = data
        self._capabilities = Capabilities(
            server_version=server_version,
            server_side_cursors=config.server_side_cursors,
            # The driver rewrites INSERT / REPLACE ... VALUES into multi-row statements of at most
            # 64 KiB and runs every other statement once per parameter set; a server error leaves
            # the earlier statements applied, so a batch is not atomic.
            atomic_execute_many=False,
            # rollback() discards a connection with an unread unbuffered stream instead of
            # draining it. A buffered stream read its result set when it ran: the executor closes
            # it before the ROLLBACK, waiting for a close of it under way in another task
            # (ADR-0001 Decision 7), and rollback() / reset() still abort the connection while
            # such a close reads a call's further results (ADR-0003 Decision 5 (d), (e)).
            rollback_discards_open_streams=config.server_side_cursors,
        )

    async def close(self) -> None:
        pool, self._pool = self._pool, None
        turns, self._turns = self._turns, None
        self._capabilities = None  # known only while open
        self._server_data = None
        password, self._password = self._password, None
        if pool is None:
            return
        try:
            pool.close()
            if password is not None:
                password.stop()  # it runs under the lock of the pool, which could not close
            # Borrows waiting for a turn raise "the pool is closed" now, as with psycopg_pool: each passes this one
            # on. It is one turn too many, which is safe because the pool lends nothing any more.
            turns.release()
            try:
                async with asyncio.timeout(_CLOSE_TIMEOUT):
                    await pool.wait_closed()  # waits for every borrowed connection
            except TimeoutError:
                borrowed = [] if self._killer is None else self._killer.connected()
                pool.terminate()
                for raw in borrowed:  # their borrows end too late for a KILL
                    if not raw.connected:  # not an idle one the wait left open
                        self._dropped(raw)
                async with asyncio.timeout(_CLOSE_TIMEOUT):
                    await pool.wait_closed()
        finally:
            # After the pool, whose last borrows may still ask for a KILL.
            killer, self._killer = self._killer, None
            if killer is not None:
                await killer.close(_CLOSE_TIMEOUT)

    def connection(self) -> _Borrow:
        """Borrow a connection (``async with``); it goes back to the pool on exit."""
        if self._pool is None:
            raise RuntimeError("MySQLDriver is not open")
        return _Borrow(self)

    def is_disconnect(self, exc: BaseException) -> bool:
        return is_disconnect(exc)

    def pool_stats(self) -> PoolStats:
        """Read-only pool counters (zeros when closed). ``waiting`` counts acquires in progress."""
        pool = self._pool
        if pool is None:
            return PoolStats(0, 0, 0)
        return PoolStats(
            in_use=pool.size - pool.freesize, idle=pool.freesize, waiting=self._waiting
        )

    def _dropped(self, raw: Any) -> None:
        """``raw`` was closed on this side while it was borrowed: a cancel, a stream dropped or not
        drained in time, a lost connection (as its borrow ends), or ``close()`` giving up on it. The one
        place that asks for a KILL."""
        killer = self._killer
        kill = killer is not None and killer.request(raw)
        logger.debug(
            "asyncopation: a connection of %r was closed while borrowed; its statement may still run"
            " in session %s (KILL %s)",
            self._config.alias,
            raw.thread_id(),
            "queued" if kill else "not queued now",
        )

    def _password_function(self) -> passwords.PasswordFunction | None:
        """A caller of the project's function: one for each opened pool, and one for its KILLs."""
        config = self._config
        if config.password_function is None:
            return None
        return passwords.PasswordFunction(
            config.alias,
            config.password_function,
            config.acquire_timeout,
            remember=False,
            encoding="latin1",
        )

    async def _probe(self, password: passwords.PasswordFunction | None) -> MySQLServerData:
        """First, direct connection: runs Django's ``mysql_server_data`` ``SELECT`` once.

        The connection and its query are one login under ``connect_timeout``; the password
        function's own time is not counted (ADR-0027 Decision 6).
        """
        config = self._config
        original: BaseException | None = None
        data: MySQLServerData | None = None
        row: Any = None
        raw: Any = None
        deadline = _LoginDeadline(config.connect_timeout)
        limited_password = None if password is None else _LoginPassword(password, deadline)
        try:
            async with deadline:
                raw = await _connect_raw(
                    config, limited_password, pooled=False, abort_until_done=True
                )
                try:
                    async with raw.cursor() as cursor:
                        await cursor.execute(MYSQL_SERVER_DATA_SQL)
                        row = await cursor.fetchone()
                    raw.__dict__.pop("close", None)
                    await raw.ensure_closed()
                    raw = None
                except BaseException:
                    if raw is not None:
                        _abort_connection(raw)
                        raw.__dict__.pop("close", None)
                        raw = None
                    raise
            data = MySQLServerData.from_row(row)
        except Exception as exc:
            if raw is not None:
                _abort_connection(raw)
                raw = None
            if isinstance(exc, TimeoutError) and deadline.expired():
                raise_login_timeout(exc, config.connect_timeout, config.alias)
            clear_library_frames(exc, "asyncmy")
            original = passwords.password_error(exc)
            if original is None:
                raise_translated(exc)
        except BaseException as exc:
            if raw is not None:
                _abort_connection(raw)
                raw = None
            clear_library_frames(exc, "asyncmy")
            raise
        if original is not None:
            try:
                passwords.raise_password_error(original)
            finally:
                del original
        assert data is not None
        return data


def _with_password(kwargs: dict[str, Any], password: Any) -> dict[str, Any]:
    return kwargs if password is None else {**kwargs, "password_creator": password}


class _Borrow:
    """``async with driver.connection()``: a class (not a generator context manager) because this
    is the hot path."""

    __slots__ = ("_connection", "_driver", "_pool", "_raw", "_turns")

    def __init__(self, driver: MySQLDriver) -> None:
        self._driver = driver

    async def __aenter__(self) -> MySQLConnection:
        driver = self._driver
        config = driver._config
        pool = driver._pool
        turns = driver._turns
        if pool is None:
            raise RuntimeError("MySQLDriver is not open")
        if config.max_waiting and driver._waiting >= config.max_waiting:
            raise OperationalError(
                f"too many acquires waiting for a connection of {config.alias!r} "
                f"(max_waiting={config.max_waiting})"
            )
        driver._waiting += 1
        deadline = asyncio.timeout(config.acquire_timeout)
        try:
            # One `asyncio.timeout` block, no task of its own: asyncmy's `_acquire` has no await
            # between taking a connection and returning it, so a timeout or cancel can never land
            # after a connection was checked out (ADR-0001 Decision 8); the health check and
            # `kill_on_cancel` await after it and hand the connection back when they are interrupted.
            # The semaphore takes a turn back itself when the wait for it is interrupted.
            async with deadline:
                await turns.acquire()
                try:
                    raw = await self._acquire(pool, config.health_checks, driver._killer)
                except BaseException as exc:
                    turns.release()
                    clear_library_frames(exc, "asyncmy")  # auth.py has the password in variables
                    raise
        except TimeoutError as exc:
            if deadline.expired():
                cause = passwords.interrupted_call(exc)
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
            _raise_acquire_error(exc, config.alias)
        finally:
            driver._waiting -= 1
        self._raw = raw
        self._pool = pool
        self._turns = turns
        self._connection = MySQLConnection(raw, server_side_cursors=config.server_side_cursors)
        return self._connection

    @staticmethod
    async def _acquire(pool: Any, health_checks: bool, killer: Killer | None) -> Any:
        while True:
            raw = await pool.acquire()
            if health_checks:
                try:
                    await raw.ping(reconnect=False)
                except BaseException as exc:
                    await _drop(pool, raw)
                    if isinstance(exc, asyncmy.errors.Error):
                        continue  # dead idle connection: try another
                    raise
            if killer is None or killer.knows(raw):
                return raw
            try:
                await killer.learn(raw)
            except BaseException:
                await _drop(pool, raw)
                raise
            if raw.connected:
                return raw
            await _drop(pool, raw)
            killer = None  # lost while it was asked: the next one is borrowed as it is

    async def __aexit__(self, *exc_info: object) -> None:
        connection = self._connection
        raw = self._raw
        try:
            await connection.reset()
        finally:
            try:
                connection.release()
                if not raw.connected:
                    self._driver._dropped(raw)
                await self._pool.release(raw)
            finally:
                self._turns.release()  # after the pool has the connection back


def _raise_acquire_error(exc: Exception, alias: str) -> NoReturn:
    try:
        passwords.raise_carried(exc)
        if isinstance(exc, RuntimeError) and "closing pool" in str(exc):
            # asyncmy: the pool is closing (a close() raced this acquire); psycopg_pool's
            # `PoolClosed` is an OperationalError too.
            raise OperationalError(f"the connection pool of {alias!r} is closed") from exc
        raise_translated(exc)
    finally:
        del exc  # no reference cycle through its traceback (see `raise_as`)


async def _fill_pool(
    pool: Any,
    config: MySQLConfig,
    password: passwords.PasswordFunction | None,
    *,
    sql_auto_is_null: bool,
) -> None:
    """Fill ``min_size`` connections of a pool created with ``minsize=0``.

    Creating a pool with a non-zero ``minsize`` loses the pool handle when a later initial
    connection fails inside ``asyncmy.create_pool``; filling it here leaves the handle for
    ``_close_pool`` to close the connections that were already opened. Each connection is opened
    directly under its own ``connect_timeout`` deadline and added to the pool's free list;
    ``fill_free_pool(False)`` also recycles old or broken free connections and could open more
    than one connection under a single deadline.
    """
    min_size = config.pool_kwargs["minsize"]
    if not min_size:
        return
    pool._minsize = min_size
    for _ in range(min_size):
        deadline = _LoginDeadline(config.connect_timeout)
        limited = None if password is None else _LoginPassword(password, deadline)
        raw: Any = None
        try:
            async with deadline:
                raw = await _connect_pool_member(
                    config,
                    limited,
                    sql_auto_is_null=sql_auto_is_null,
                )
                pool._free.append(raw)
                raw = None
        except TimeoutError as exc:
            if raw is not None:
                _abort_connection(raw)
                raw = None
            if deadline.expired():
                raise_login_timeout(exc, config.connect_timeout, config.alias)
            raise
        except BaseException:
            if raw is not None:
                _abort_connection(raw)
                raw = None
            raise


async def _close_pool(pool: Any) -> None:
    """Close a pool whose open failed during warm-up, including the connections already opened.

    The drain is bounded by ``_CLOSE_TIMEOUT`` and shielded from cancellation, because asyncmy's
    ``wait_closed()`` stops after the connection it is draining when cancelled and leaves the rest
    of the unpublished pool open. Past the bound (or cancellation), the remaining connections are
    closed abruptly without waiting for a TLS close_notify.
    """
    pool.close()
    _abort_pool_connections(pool)
    closing = asyncio.ensure_future(pool.wait_closed())
    cancelled: list[asyncio.CancelledError] = []
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _CLOSE_TIMEOUT
    while not closing.done():
        remaining = deadline - loop.time()
        if remaining <= 0:
            closing.cancel()
            break
        try:
            await asyncio.wait_for(asyncio.shield(closing), timeout=remaining)
        except TimeoutError:
            closing.cancel()
            break
        except asyncio.CancelledError as exc:
            cancelled.append(exc)
        except Exception:
            break
    while not closing.done():
        try:
            await asyncio.wait({closing})
        except asyncio.CancelledError as exc:
            cancelled.append(exc)
        except Exception:
            break
    if not closing.cancelled():
        closing.exception()  # consume it; the open's own failure is what gets raised
    _abort_pool_connections(pool)
    for name in ("_free", "_used"):
        connections = getattr(pool, name, None)
        if connections is None:
            continue
        while connections:
            _abort_connection(connections.pop())
    if cancelled:
        raise cancelled[-1]


def _abort_pool_connections(pool: Any) -> None:
    """Abort every connection the pool still holds; a TLS close_notify wait is skipped."""
    for name in ("_free", "_used"):
        connections = getattr(pool, name, None)
        if connections is None:
            continue
        for connection in list(connections):
            _abort_connection(connection)


async def _drop(pool: Any, raw: Any) -> None:
    """Close a connection that failed its health check and hand it back so the pool forgets it."""
    try:
        await raw.ensure_closed()
    finally:
        await pool.release(raw)

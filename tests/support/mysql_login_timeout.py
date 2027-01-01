"""A local MySQL-protocol server for the login-timeout tests (#177), and the scenarios they drive.

It speaks just enough of the protocol for asyncmy and mysqlclient: the initial handshake, an OK for
the login, OK for `init_command`/`SET`, the result of the `mysql_server_data` SELECT, and COM_QUIT.
It can stall at any of the points that issue #177 names: right after the TCP connection, after the
greeting, during the TLS handshake, and during the first query (`init_command`).
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import socket
import sys
import time
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import Any

from asgiref.sync import sync_to_async

from asyncopation.drivers.base import PoolStats
from asyncopation.drivers.mysql import MySQLDriver
from tests.support.aio import wait_until
from tests.support.mysql_driver_drift import MY_DRIFT_SETTINGS

HOST = "127.0.0.1"
PASSWORD = "login-timeout-secret"

_CLIENT_SSL = 0x800
# LONG_PASSWORD, FOUND_ROWS, CONNECT_WITH_DB, PROTOCOL_41, SSL (optional), TRANSACTIONS,
# SECURE_CONNECTION, MULTI_STATEMENTS, MULTI_RESULTS, PLUGIN_AUTH
_BASE_CAPABILITIES = 0x1 | 0x2 | 0x8 | 0x200 | 0x2000 | 0x8000 | 0x10000 | 0x20000 | 0x80000
_OK = b"\x00\x00\x00\x02\x00\x00\x00"
_EOF = b"\xfe\x00\x00\x02\x00"
_SERVER_VERSION = "8.4.11"
_SERVER_SQL_MODE = "ONLY_FULL_GROUP_BY,STRICT_TRANS_TABLES"


def _greeting(capabilities: int) -> bytes:
    low, high = capabilities & 0xFFFF, capabilities >> 16
    return (
        b"\x0a8.4.11\x00"
        + (1).to_bytes(4, "little")
        + b"12345678\x00"
        + low.to_bytes(2, "little")
        + b"\x2d"
        + (2).to_bytes(2, "little")
        + high.to_bytes(2, "little")
        + bytes([21])
        + b"\x00" * 10
        + b"123456789012\x00"
        + b"mysql_native_password\x00"
    )


def _lenenc(value: bytes) -> bytes:
    length = len(value)
    if length < 251:
        return bytes([length]) + value
    if length < 1 << 16:
        return b"\xfc" + length.to_bytes(2, "little") + value
    return b"\xfd" + length.to_bytes(3, "little") + value


def _column(name: str, type_code: int) -> bytes:
    return (
        _lenenc(b"def")
        + _lenenc(b"")
        + _lenenc(b"")
        + _lenenc(b"")
        + _lenenc(name.encode())
        + _lenenc(b"")
        + b"\x0c"
        + (45).to_bytes(2, "little")
        + (1024).to_bytes(4, "little")
        + bytes([type_code])
        + (0).to_bytes(2, "little")
        + b"\x00"
        + b"\x00\x00"
    )


_PROBE_COLUMNS = (
    ("VERSION()", 253),
    ("@@sql_mode", 253),
    ("@@default_storage_engine", 253),
    ("@@sql_auto_is_null", 3),
    ("@@lower_case_table_names", 3),
    (
        "CONVERT_TZ('2001-01-01 01:00:00', 'UTC', 'UTC') IS NOT NULL",
        3,
    ),
)


async def _write(writer: asyncio.StreamWriter, sequence: int, payload: bytes) -> None:
    writer.write(len(payload).to_bytes(3, "little") + bytes([sequence]) + payload)
    await writer.drain()


async def _read_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    header = await reader.readexactly(4)
    length = int.from_bytes(header[:3], "little")
    return header[3], await reader.readexactly(length)


async def _until_eof(reader: asyncio.StreamReader) -> None:
    while await reader.read(4096):
        pass


async def _send_probe_result(writer: asyncio.StreamWriter, sequence: int) -> None:
    await _write(writer, sequence, b"\x06")
    sequence += 1
    for name, type_code in _PROBE_COLUMNS:
        await _write(writer, sequence, _column(name, type_code))
        sequence += 1
    await _write(writer, sequence, _EOF)
    sequence += 1
    row = (
        _lenenc(_SERVER_VERSION.encode())
        + _lenenc(_SERVER_SQL_MODE.encode())
        + _lenenc(b"InnoDB")
        + _lenenc(b"0")
        + _lenenc(b"0")
        + _lenenc(b"1")
    )
    await _write(writer, sequence, row)
    sequence += 1
    await _write(writer, sequence, _EOF)


@dataclass
class StallServer:
    """A local server; `stall_all` or `stall_on[connection_index]` names a point to hang at."""

    port: int
    tls: bool = False
    stall_all: str | None = None
    stall_on: dict[int, str] = field(default_factory=dict)
    query_delay: float = 0.0
    accepted: int = 0
    active: int = 0
    _tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    _writers: set[asyncio.StreamWriter] = field(default_factory=set)

    def next_index(self) -> int:
        self.accepted += 1
        return self.accepted

    def stall_for(self, index: int) -> str | None:
        return self.stall_on.get(index, self.stall_all)

    def stop_stalling(self) -> None:
        self.stall_all = None
        self.stall_on.clear()

    async def wait_accepted(self, count: int = 1, *, within: float = 2.0) -> None:
        async def reached() -> bool:
            return self.accepted >= count

        await wait_until(reached, within=within)

    async def wait_no_connections(self, *, within: float = 2.0) -> None:
        async def closed() -> bool:
            return self.active == 0

        await wait_until(closed, within=within)


async def _serve(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, state: StallServer, index: int
) -> None:
    stall = state.stall_for(index)
    capabilities = _BASE_CAPABILITIES | (_CLIENT_SSL if state.tls else 0)
    if stall == "connect":
        await _until_eof(reader)
        return
    await _write(writer, 0, _greeting(capabilities))
    if stall == "greeting":
        await _until_eof(reader)
        return
    sequence, _payload = await _read_packet(reader)
    if stall == "tls":
        await _until_eof(reader)
        return
    await _write(writer, sequence + 1, _OK)
    if stall == "query":
        await _read_packet(reader)
        await _until_eof(reader)
        return
    delayed = False
    while True:
        try:
            sequence, payload = await _read_packet(reader)
        except asyncio.IncompleteReadError:
            return
        if not payload:
            continue
        command = payload[0]
        if command == 1:  # COM_QUIT
            return
        if command == 3:  # COM_QUERY
            sql = payload[1:].decode("utf-8", "replace")
            if stall == "select" and "CONVERT_TZ" in sql:
                await _until_eof(reader)
                return
            if state.query_delay and not delayed:
                delayed = True
                await asyncio.sleep(state.query_delay)
            if "CONVERT_TZ" in sql:
                await _send_probe_result(writer, sequence + 1)
            else:
                await _write(writer, sequence + 1, _OK)
        else:
            await _write(writer, sequence + 1, _OK)


async def _handle(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, state: StallServer
) -> None:
    task = asyncio.current_task()
    if task is not None:
        state._tasks.add(task)
    state._writers.add(writer)
    state.active += 1
    index = state.next_index()
    try:
        with suppress(
            asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError, OSError
        ):
            await _serve(reader, writer, state, index)
    finally:
        state.active -= 1
        state._writers.discard(writer)
        if task is not None:
            state._tasks.discard(task)
        writer.close()
        with suppress(BaseException):
            await writer.wait_closed()


@asynccontextmanager
async def stall_server(
    *,
    tls: bool = False,
    stall_all: str | None = None,
    stall_on: Mapping[int, str] | None = None,
    query_delay: float = 0.0,
) -> AsyncGenerator[StallServer]:
    state = StallServer(
        port=0,
        tls=tls,
        stall_all=stall_all,
        stall_on=dict(stall_on or {}),
        query_delay=query_delay,
    )
    server = await asyncio.start_server(
        lambda reader, writer: _handle(reader, writer, state), HOST, 0
    )
    state.port = server.sockets[0].getsockname()[1]
    try:
        yield state
    finally:
        server.close()
        tasks = [task for task in state._tasks if not task.done()]
        for task in tasks:
            task.cancel()
        for writer in list(state._writers):
            writer.close()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        with suppress(TimeoutError):
            await asyncio.wait_for(server.wait_closed(), 2.0)


@dataclass
class TlsStallServer:
    """A TLS server that answers setup queries with OK and stalls on the first ``SELECT``."""

    port: int
    ca: str
    reached: asyncio.Event
    release: asyncio.Event
    _peer_socket: Any = None
    active: int = 0
    accepted: int = 0

    def peer_closed(self) -> bool:
        sock = self._peer_socket
        if sock is None:
            return False
        try:
            data = sock.recv(1, socket.MSG_PEEK)
        except (BlockingIOError, InterruptedError):
            return False
        except OSError:
            return True
        return data == b""

    async def wait_reached(self, *, within: float = 2.0) -> bool:
        async def reached() -> bool:
            return self.reached.is_set()

        with suppress(TimeoutError):
            await wait_until(reached, within=within)
        return self.reached.is_set()

    async def wait_peer_closed(self, *, within: float = 1.5) -> bool:
        async def closed() -> bool:
            return self.peer_closed()

        with suppress(TimeoutError):
            await wait_until(closed, within=within)
        return self.peer_closed()


async def _serve_tls_stall(listener: socket.socket, context: Any, state: TlsStallServer) -> None:
    from tests.support.mysql_cleartext_server import _OK, _greet, _read

    loop = asyncio.get_running_loop()
    try:
        sock, _ = await loop.sock_accept(listener)
    except (OSError, asyncio.CancelledError):
        return
    writer: asyncio.StreamWriter | None = None
    peek = sock.dup()
    peek.setblocking(False)
    state._peer_socket = peek
    state.active += 1
    state.accepted += 1
    with sock:
        try:
            with suppress(asyncio.IncompleteReadError, ConnectionError, OSError):
                sequence, reader, writer = await _greet(sock, context)
                writer.write(len(_OK).to_bytes(3, "little") + bytes([sequence + 1]) + _OK)
                await writer.drain()
                packet_sequence, payload = await _read(reader)
                while b"SELECT" not in payload.upper():
                    writer.write(
                        len(_OK).to_bytes(3, "little") + bytes([(packet_sequence + 1) & 0xFF]) + _OK
                    )
                    await writer.drain()
                    packet_sequence, payload = await _read(reader)
                state.reached.set()
                writer.transport.pause_reading()
                await state.release.wait()
        finally:
            state.active -= 1
            if writer is not None:
                transport = writer.transport
                abort = getattr(transport, "abort", None)
                if abort is not None:
                    abort()
                else:
                    writer.close()
                with suppress(BaseException):
                    await writer.wait_closed()
            with suppress(OSError):
                peek.close()


@asynccontextmanager
async def tls_stall_server(folder: Any) -> AsyncGenerator[TlsStallServer]:
    from tests.support.mysql_cleartext_server import _certificates

    ca, context = _certificates(folder)
    listener = socket.create_server((HOST, 0))
    listener.setblocking(False)
    state = TlsStallServer(listener.getsockname()[1], ca, asyncio.Event(), asyncio.Event())
    serving = asyncio.create_task(_serve_tls_stall(listener, context, state))
    try:
        yield state
    finally:
        state.release.set()
        serving.cancel()
        with suppress(asyncio.CancelledError):
            await serving
        listener.close()


def driver_for(
    server: StallServer | TlsStallServer,
    *,
    options: dict[str, Any] | None = None,
    pool: dict[str, Any] | None = None,
    password: Any = None,
    overrides: dict[str, Any] | None = None,
) -> MySQLDriver:
    settings: dict[str, Any] = copy.deepcopy(MY_DRIFT_SETTINGS)
    settings.update(
        {
            "HOST": HOST,
            "PORT": server.port,
            "USER": "user",
            "PASSWORD": PASSWORD,
            "NAME": "testdb",
            "OPTIONS": dict(options or {}),
        }
    )
    settings.update(overrides or {})
    asyncopation: dict[str, Any] = {}
    if pool is not None:
        asyncopation["pool"] = pool
    if password is not None:
        asyncopation["password"] = password
    if asyncopation:
        settings["ASYNCOPATION"] = asyncopation
    return MySQLDriver.from_settings("default", settings, use_tz=True, time_zone="UTC")


@dataclass(frozen=True)
class OpenFailure:
    error: BaseException | None
    elapsed: float
    stats: PoolStats
    open_connections: int
    accepted: int
    disconnect: bool
    driver_open: bool


async def open_error(driver: MySQLDriver) -> tuple[BaseException | None, float]:
    started = time.monotonic()
    error: BaseException | None = None
    try:
        await driver.open()
    except BaseException as exc:
        error = exc
    return error, time.monotonic() - started


@dataclass(frozen=True)
class TlsInterruption:
    error: BaseException | None
    reached: bool
    closed: bool


async def cancel_tls_open(driver: MySQLDriver, server: TlsStallServer) -> TlsInterruption:
    task = asyncio.create_task(driver.open())
    reached = await server.wait_reached(within=2.0)
    task.cancel()
    error: BaseException | None = None
    try:
        await task
    except BaseException as exc:
        error = exc
    closed = await server.wait_peer_closed(within=1.0)
    return TlsInterruption(error, reached, closed)


async def time_out_tls_open(
    driver: MySQLDriver, server: TlsStallServer, *, within: float = 0.5
) -> TlsInterruption:
    task = asyncio.create_task(driver.open())
    reached = await server.wait_reached(within=2.0)
    error: BaseException | None = None
    try:
        async with asyncio.timeout(within):
            await task
    except BaseException as exc:
        error = exc
    with suppress(BaseException):
        await task
    closed = await server.wait_peer_closed(within=1.0)
    return TlsInterruption(error, reached, closed)


async def open_failing(driver: MySQLDriver, server: StallServer) -> OpenFailure:
    """Open `driver` against `server`; wait for the server to see every connection closed."""
    started = time.monotonic()
    error: BaseException | None = None
    try:
        await driver.open()
    except BaseException as exc:
        error = exc
    elapsed = time.monotonic() - started
    with suppress(TimeoutError):
        await server.wait_no_connections(within=2.0)
    active = server.active
    stats = driver.pool_stats()
    disconnect = False if error is None else driver.is_disconnect(error)
    if error is None:
        await driver.close()
    return OpenFailure(
        error, elapsed, stats, active, server.accepted, disconnect, driver._pool is not None
    )


@dataclass(frozen=True)
class OpenOk:
    error: BaseException | None
    idle: int
    in_use: int
    active: int
    accepted: int


async def open_normally(driver: MySQLDriver, server: StallServer) -> OpenOk:
    error: BaseException | None = None
    try:
        await driver.open()
    except BaseException as exc:
        error = exc
    stats = driver.pool_stats()
    await driver.close()
    with suppress(TimeoutError):
        await server.wait_no_connections(within=2.0)
    return OpenOk(error, stats.idle, stats.in_use, server.active, server.accepted)


@dataclass(frozen=True)
class Retry:
    failure: OpenFailure
    error: BaseException | None
    idle: int
    active: int


async def fail_then_retry(
    server: StallServer,
    *,
    options: dict[str, Any],
    stall_all: str | None = None,
    stall_on: Mapping[int, str] | None = None,
    pool: dict[str, Any] | None = None,
) -> Retry:
    """Stall, fail, then stop stalling and open the same driver again successfully."""
    server.stall_all = stall_all
    server.stall_on.update(stall_on or {})
    driver = driver_for(server, options=options, pool=pool)
    failure = await open_failing(driver, server)
    server.stop_stalling()
    error: BaseException | None = None
    idle = 0
    try:
        await driver.open()
        idle = driver.pool_stats().idle
    except BaseException as exc:
        error = exc
    finally:
        await driver.close()
    with suppress(TimeoutError):
        await server.wait_no_connections(within=2.0)
    return Retry(failure, error, idle, server.active)


@dataclass(frozen=True)
class CancelOutcome:
    cancelled: bool
    error: BaseException | None
    active: int
    retry_error: BaseException | None
    retry_idle: int


async def cancel_open_then_retry(
    server: StallServer, *, outer_timeout: float | None
) -> CancelOutcome:
    """Cancel the login (by task.cancel() or an enclosing asyncio.timeout), then retry."""
    driver = driver_for(server, options={"connect_timeout": 5})
    task: asyncio.Task[None] | None = None
    cancelled = False
    error: BaseException | None = None
    if outer_timeout is None:
        task = asyncio.create_task(driver.open())
        await server.wait_accepted(1)
        task.cancel()
        await asyncio.wait([task])
        cancelled = task.cancelled()
        if not cancelled:
            error = task.exception()
    else:

        async def open_with_timeout() -> None:
            async with asyncio.timeout(outer_timeout):
                await driver.open()

        task = asyncio.create_task(open_with_timeout())
        await server.wait_accepted(1)
        await asyncio.wait([task])
        if not task.cancelled():
            error = task.exception()
    with suppress(TimeoutError):
        await server.wait_no_connections(within=2.0)
    active = server.active
    server.stop_stalling()
    retry_error: BaseException | None = None
    retry_idle = 0
    try:
        await driver.open()
        retry_idle = driver.pool_stats().idle
    except BaseException as exc:
        retry_error = exc
    finally:
        await driver.close()
    with suppress(TimeoutError):
        await server.wait_no_connections(within=2.0)
    return CancelOutcome(cancelled, error, active, retry_error, retry_idle)


@dataclass(frozen=True)
class PasswordOutcome:
    error: BaseException | None
    elapsed: float
    calls: int
    finished_calls: int
    active: int


class SlowPassword:
    """A password function that takes `delay` seconds; records how far it got."""

    def __init__(self, password: str, delay: float) -> None:
        self.password = password
        self.delay = delay
        self.calls = 0
        self.finished_calls = 0

    async def __call__(self, alias: str = "") -> str:
        self.calls += 1
        await asyncio.sleep(self.delay)
        self.finished_calls += 1
        return self.password


async def open_with_slow_password(
    server: StallServer,
    *,
    connect_timeout: float,
    pool_timeout: float,
    password: SlowPassword,
) -> PasswordOutcome:
    driver = driver_for(
        server,
        options={"connect_timeout": connect_timeout},
        pool={"min_size": 0, "max_size": 1, "timeout": pool_timeout},
        password=password,
    )
    started = time.monotonic()
    error: BaseException | None = None
    try:
        await driver.open()
    except BaseException as exc:
        error = exc
    elapsed = time.monotonic() - started
    with suppress(TimeoutError):
        await server.wait_no_connections(within=2.0)
    active = server.active
    if error is None:
        await driver.close()
    return PasswordOutcome(error, elapsed, password.calls, password.finished_calls, active)


class HangingPassword:
    def __init__(self) -> None:
        self.started = asyncio.Event()

    async def __call__(self, alias: str) -> str:
        self.started.set()
        await asyncio.Event().wait()
        return "unused"


class CancellablePassword:
    """Hangs on the first call until cancelled or released, then works normally."""

    def __init__(self, password: str) -> None:
        self.password = password
        self.hang = True
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = False
        self.calls = 0

    async def __call__(self, alias: str) -> str:
        self.calls += 1
        self.started.set()
        if self.hang:
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        return self.password


@dataclass(frozen=True)
class CancelPasswordOutcome:
    cancelled: bool
    error: BaseException | None
    function_cancelled: bool
    active: int
    retry_error: BaseException | None
    retry_idle: int
    calls: int


async def cancel_open_during_password_then_retry(server: StallServer) -> CancelPasswordOutcome:
    password = CancellablePassword("function-password")
    driver = driver_for(
        server,
        options={"connect_timeout": 5},
        pool={"min_size": 1, "max_size": 1, "timeout": 2},
        password=password,
    )
    task = asyncio.create_task(driver.open())
    await password.started.wait()
    task.cancel()
    await asyncio.wait([task])
    cancelled = task.cancelled()
    error = None if cancelled else task.exception()
    with suppress(TimeoutError):
        await server.wait_no_connections(within=2.0)
    active = server.active
    password.hang = False
    password.release.set()
    retry_error: BaseException | None = None
    retry_idle = 0
    try:
        await driver.open()
        retry_idle = driver.pool_stats().idle
    except BaseException as exc:
        retry_error = exc
    finally:
        await driver.close()
    with suppress(TimeoutError):
        await server.wait_no_connections(within=2.0)
    return CancelPasswordOutcome(
        cancelled,
        error,
        password.cancelled,
        active,
        retry_error,
        retry_idle,
        password.calls,
    )


@dataclass(frozen=True)
class BorrowOutcome:
    open_error: BaseException | None
    borrow_error: BaseException | None
    calls: int
    finished_calls: int
    active: int
    pool_uses_original_password_function: bool
    borrow_connection_uses_original_password_function: bool


async def open_then_borrow_with_slow_password(server: StallServer) -> BorrowOutcome:
    password = SlowPassword("function-password", 0.35)
    driver = driver_for(
        server,
        options={"connect_timeout": 0.15},
        pool={"min_size": 0, "max_size": 1, "timeout": 2.0},
        password=password,
    )
    open_error: BaseException | None = None
    borrow_error: BaseException | None = None
    pool_uses_original = False
    borrow_uses_original = False
    try:
        await driver.open()
    except BaseException as exc:
        open_error = exc
    pool = driver._pool
    if open_error is None and pool is not None:
        pool_uses_original = pool._conn_kwargs.get("password_creator") is driver._password
        try:
            async with driver.connection():
                pass
        except BaseException as exc:
            borrow_error = exc
        if borrow_error is None:
            borrow_uses_original = all(
                getattr(connection, "_password_creator", None) is driver._password
                for connection in pool._free
            )
    await driver.close()
    with suppress(TimeoutError):
        await server.wait_no_connections(within=2.0)
    return BorrowOutcome(
        open_error,
        borrow_error,
        password.calls,
        password.finished_calls,
        server.active,
        pool_uses_original,
        borrow_uses_original,
    )


@dataclass(frozen=True)
class PasswordTimeoutOutcome:
    error: BaseException | None
    cause: BaseException | None
    elapsed: float
    active: int


async def open_with_hanging_password(
    server: StallServer, *, connect_timeout: float, pool_timeout: float
) -> PasswordTimeoutOutcome:
    password = HangingPassword()
    driver = driver_for(
        server,
        options={"connect_timeout": connect_timeout},
        pool={"min_size": 0, "max_size": 1, "timeout": pool_timeout},
        password=password,
    )
    started = time.monotonic()
    error: BaseException | None = None
    try:
        await driver.open()
    except BaseException as exc:
        error = exc
    elapsed = time.monotonic() - started
    cause = None if error is None else error.__cause__
    with suppress(TimeoutError):
        await server.wait_no_connections(within=2.0)
    active = server.active
    if error is None:
        await driver.close()
    return PasswordTimeoutOutcome(error, cause, elapsed, active)


class FixedPassword:
    """A password function whose secret is not in the frame's readable locals."""

    __slots__ = ("_secret",)

    def __init__(self, secret: str) -> None:
        self._secret = secret

    async def __call__(self, alias: str) -> str:
        return self._secret


@dataclass(frozen=True)
class ReportOutcome:
    error: BaseException | None
    html: str


async def report_after_login_timeout(
    server: StallServer, *, mode: str, secret: str
) -> ReportOutcome:
    """`mode`: "setting" (PASSWORD) or "function" (the password function returns `secret`)."""
    if mode == "setting":
        driver = driver_for(server, options={"connect_timeout": 0.1})
    else:
        driver = driver_for(
            server,
            options={"connect_timeout": 0.1},
            pool={"min_size": 0, "max_size": 1, "timeout": 2},
            password=FixedPassword(secret),
        )
    del secret  # this frame is in the report of the error
    try:
        await driver.open()
    except Exception:
        from django.views.debug import ExceptionReporter

        html = ExceptionReporter(None, *sys.exc_info()).get_traceback_html()
        error = sys.exc_info()[1]
        with suppress(TimeoutError):
            await server.wait_no_connections(within=2.0)
        return ReportOutcome(error, html)
    raise AssertionError("the login must time out")


@dataclass(frozen=True)
class DjangoComparison:
    async_error: BaseException | None
    sync_error: BaseException | None
    async_elapsed: float
    sync_elapsed: float


def _django_error(settings: dict[str, Any]) -> tuple[BaseException | None, float]:
    """Django's `ensure_connection()` connection phase, with its error translation."""
    from django.db.backends.mysql.base import DatabaseWrapper
    from django.db.utils import DatabaseErrorWrapper

    wrapper = DatabaseWrapper(settings, "default")
    started = time.monotonic()
    connection: Any = None
    try:
        params = wrapper.get_connection_params()
        with DatabaseErrorWrapper(wrapper):
            connection = wrapper.get_new_connection(params)
    except Exception as exc:
        return exc, time.monotonic() - started
    else:
        return None, time.monotonic() - started
    finally:
        if connection is not None:
            connection.close()


async def compare_silent_server_with_django(
    server: StallServer, *, connect_timeout: float
) -> DjangoComparison:
    driver = driver_for(server, options={"connect_timeout": connect_timeout})
    failure = await open_failing(driver, server)
    settings: dict[str, Any] = copy.deepcopy(MY_DRIFT_SETTINGS)
    settings.update(
        {
            "HOST": HOST,
            "PORT": server.port,
            "USER": "user",
            "PASSWORD": PASSWORD,
            "NAME": "testdb",
            "OPTIONS": {"connect_timeout": connect_timeout},
        }
    )
    sync_error, sync_elapsed = await sync_to_async(_django_error)(settings)
    return DjangoComparison(failure.error, sync_error, failure.elapsed, sync_elapsed)


@dataclass(frozen=True)
class InitCommandComparison:
    async_error: BaseException | None
    async_elapsed: float
    sync_error: BaseException | None
    sync_elapsed: float


async def compare_slow_init_command_with_django(
    server: StallServer, *, connect_timeout: float
) -> InitCommandComparison:
    driver = driver_for(
        server,
        options={"connect_timeout": connect_timeout, "init_command": "SET @login_timeout = 1"},
    )
    failure = await open_failing(driver, server)
    settings: dict[str, Any] = copy.deepcopy(MY_DRIFT_SETTINGS)
    settings.update(
        {
            "HOST": HOST,
            "PORT": server.port,
            "USER": "user",
            "PASSWORD": PASSWORD,
            "NAME": "testdb",
            "OPTIONS": {
                "connect_timeout": connect_timeout,
                "init_command": "SET @login_timeout = 1",
            },
        }
    )
    sync_error, sync_elapsed = await sync_to_async(_django_error)(settings)
    return InitCommandComparison(failure.error, failure.elapsed, sync_error, sync_elapsed)


@asynccontextmanager
async def configured_alias(
    server: StallServer, *, connect_timeout: float, pool: dict[str, Any] | None = None
) -> AsyncGenerator[None]:
    """The project's `default` alias as a MySQL alias pointed at `server`, configured."""
    from django.db import connections

    from asyncopation.connection import configure, registry
    from tests.support.lifecycle.checks import teardown_lifecycle

    databases = copy.deepcopy(dict(connections.settings))
    databases["default"] = {
        **databases["default"],
        "ENGINE": "django.db.backends.mysql",
        "NAME": "testdb",
        "USER": "user",
        "PASSWORD": PASSWORD,
        "HOST": HOST,
        "PORT": str(server.port),
        "OPTIONS": {"connect_timeout": connect_timeout},
        "ASYNCOPATION": {} if pool is None else {"pool": pool},
    }
    registry.reset()
    try:
        with contextlib.ExitStack() as stack:
            from unittest import mock

            stack.enter_context(mock.patch.dict(connections.__dict__, {"settings": databases}))
            configure()
            try:
                yield
            finally:
                await teardown_lifecycle()
    finally:
        configure()


async def setup_error() -> BaseException | None:
    from asyncopation import setup

    try:
        await setup(["default"])
    except BaseException as exc:
        return exc
    return None


async def first_query_error() -> BaseException | None:
    from asyncopation import aq
    from harness.catalog.models import Book

    try:
        await aq(Book.objects.all()).alist()
    except BaseException as exc:
        return exc
    return None


async def setup_fails_then_retries(
    server: StallServer,
) -> tuple[BaseException | None, BaseException | None]:
    first = await setup_error()
    server.stop_stalling()
    second = await setup_error()
    from asyncopation.connection import close

    await close()
    return first, second


def tls_options() -> dict[str, Any]:
    return {"ssl": {"verify_mode": False}}


@dataclass(frozen=True)
class OptionsCreatorOutcome:
    error: BaseException | None
    elapsed: float
    calls: int
    finished_calls: int
    active: int
    accepted: int


async def open_with_slow_options_password_creator(
    server: StallServer, *, connect_timeout: float
) -> OptionsCreatorOutcome:
    creator = SlowPassword("function-password", 0.35)
    driver = driver_for(
        server,
        options={"connect_timeout": connect_timeout, "password_creator": creator},
    )
    failure = await open_failing(driver, server)
    return OptionsCreatorOutcome(
        failure.error,
        failure.elapsed,
        creator.calls,
        creator.finished_calls,
        failure.open_connections,
        failure.accepted,
    )


@dataclass(frozen=True)
class FillBorrowOutcome:
    open_error: BaseException | None
    borrow_error: BaseException | None
    calls: int
    finished_calls: int
    active: int
    pool_uses_original_password_function: bool
    adapters_cleared: bool


async def open_fill_and_borrow_with_slow_password(server: StallServer) -> FillBorrowOutcome:
    password = SlowPassword("function-password", 0.35)
    driver = driver_for(
        server,
        options={"connect_timeout": 0.15},
        pool={"min_size": 1, "max_size": 2, "timeout": 2.0},
        password=password,
    )
    open_error: BaseException | None = None
    borrow_error: BaseException | None = None
    pool_uses_original = False
    adapters_cleared = False
    try:
        await driver.open()
    except BaseException as exc:
        open_error = exc
    if open_error is None:
        pool = driver._pool
        creator = None if pool is None else pool._conn_kwargs.get("password_creator")
        pool_uses_original = creator is driver._password
        free = [] if pool is None else list(pool._free)
        adapters_cleared = all(
            getattr(getattr(connection, "_password_creator", None), "_deadline", None) is None
            for connection in free
        )
        try:
            async with driver.connection(), driver.connection():
                pass
        except BaseException as exc:
            borrow_error = exc
    await driver.close()
    with suppress(TimeoutError):
        await server.wait_no_connections(within=2.0)
    return FillBorrowOutcome(
        open_error,
        borrow_error,
        password.calls,
        password.finished_calls,
        server.active,
        pool_uses_original,
        adapters_cleared,
    )


@dataclass(frozen=True)
class CancelSetupOutcome:
    cancelled: bool
    error: BaseException | None
    active: int
    retry_error: BaseException | None
    retry_active: int


async def cancel_setup_during_min_size_fill(server: StallServer) -> CancelSetupOutcome:
    from asyncopation import setup
    from asyncopation.connection import close

    task = asyncio.create_task(setup(["default"]))
    await server.wait_accepted(3)
    task.cancel()
    await asyncio.wait([task])
    cancelled = task.cancelled()
    error = None if cancelled else task.exception()
    with suppress(TimeoutError):
        await server.wait_no_connections(within=2.0)
    active = server.active
    server.stop_stalling()
    retry_error: BaseException | None = None
    try:
        await setup(["default"])
    except BaseException as exc:
        retry_error = exc
    finally:
        await close()
    with suppress(TimeoutError):
        await server.wait_no_connections(within=2.0)
    return CancelSetupOutcome(cancelled, error, active, retry_error, server.active)

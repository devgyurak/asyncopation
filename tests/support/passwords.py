"""Support for the password-function tests (ADR-0027): recorders, errors and temporary logins."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import functools
import inspect
import logging
import os
import time
import uuid
from collections.abc import AsyncGenerator, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, cast
from unittest import mock

from harness.settings import VENDOR

SECRET_RESULT = "a-result-that-must-not-be-shown"


async def project_password(alias: str) -> str:
    return os.environ["ASYNCOPATION_PROJECT_PASSWORD"]


async def wrong_type_password(alias: str) -> Any:
    return SECRET_RESULT


class ForwardedAsyncCodeProxy:
    """A synchronous callable that forwards an async function's ``__code__``."""

    __code__ = wrong_type_password.__code__

    def __call__(self, alias: str) -> str:
        return "pw"


class ForgingClassProxy:
    """A synchronous callable that reports its wrapped async function's ``__class__``."""

    __code__ = wrong_type_password.__code__

    @property
    def __class__(self) -> type:
        return type(wrong_type_password)

    def __call__(self, alias: str) -> str:
        return "pw"


def password_error_receiver(error: BaseException) -> Any:
    async def receiver(signal: Any, sender: Any, **named: Any) -> None:
        raise error

    return receiver


class SyncPartial(functools.partial):
    def __call__(self, alias: str) -> str:
        return "pw"


class AsyncPartial(functools.partial):
    async def __call__(self, alias: str) -> str:
        return await super().__call__(alias)


class CancelledFuturePassword:
    async def __call__(self, alias: str) -> str:
        task = asyncio.create_task(asyncio.Event().wait())
        task.cancel("provider-secret-cancelled")
        await task
        return "pw"


@inspect.markcoroutinefunction
def marked_sync_password(alias: str) -> str:
    return "pw"


async def returns_a_list(alias: str) -> Any:
    return [SECRET_RESULT]


class ChainedPassword:
    """A password function whose error is raised from another error."""

    def __init__(self) -> None:
        self.inner = ValueError("inner")
        self.outer = OSError("outer")

    async def __call__(self, alias: str) -> str:
        try:
            raise self.inner
        except ValueError:
            raise self.outer from self.inner
        return SECRET_RESULT


@dataclass(frozen=True)
class FrozenPasswordError(Exception):
    """An exception whose class freezes attribute assignment."""

    message: str


class NonLatin1Password:
    """A MySQL-family password function returning a character asyncmy cannot encode."""

    value = "pw-\u20ac-SECRET"

    async def __call__(self, alias: str) -> str:
        return self.value


class GroupPassword:
    """A password function raising an ExceptionGroup with a traced member."""

    def __init__(self) -> None:
        self.inner = ValueError("inner")
        self.group: ExceptionGroup[ValueError] | None = None

    async def __call__(self, alias: str) -> str:
        try:
            raise self.inner
        except ValueError:
            self.group = ExceptionGroup("password group", [self.inner])
            raise self.group from self.inner
        return SECRET_RESULT


class RecordingPassword:
    """An async password function that records every call and can fail or hang on demand."""

    def __init__(self, password: str) -> None:
        self.password = password
        self.error: BaseException | None = None
        self.fail_from_call: int | None = None
        self.hang = False
        self.hang_from_call: int | None = None
        self.calls: list[str] = []
        self.returned: list[str] = []
        self.started = asyncio.Event()
        self.hang_started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.release = asyncio.Event()
        self.finished = asyncio.Event()
        self.finished_calls = 0

    async def __call__(self, alias: str) -> str:
        self.calls.append(alias)
        self.started.set()
        try:
            if self.hang or (
                self.hang_from_call is not None and len(self.calls) >= self.hang_from_call
            ):
                self.hang_started.set()
                try:
                    await self.release.wait()
                except asyncio.CancelledError:
                    self.cancelled.set()
                    raise
            if self.error is not None and (
                self.fail_from_call is None or len(self.calls) >= self.fail_from_call
            ):
                raise self.error
            self.returned.append(self.password)
            return self.password
        finally:
            self.finished_calls += 1
            self.finished.set()


def make_password_error(kind: str) -> BaseException:
    """A fresh OSError, TimeoutError or database-library error for the configured backend."""
    if kind == "oserror":
        return OSError("the token service did not answer")
    if kind == "timeout":
        return TimeoutError("the token service timed out")
    if kind == "library":
        return library_error()
    raise ValueError(kind)


def library_error() -> BaseException:
    """An error of the database driver library that is_disconnect() would take for a lost connection."""
    if VENDOR == "postgresql":
        import psycopg

        return psycopg.OperationalError("the token service did not answer")
    if VENDOR in ("mysql", "mariadb"):
        import asyncmy.errors

        return asyncmy.errors.OperationalError(2013, "the token service did not answer")
    from tests.support.oracle_fakes import client_error

    return client_error("DPY-4011")


@dataclass
class TempLogin:
    """A database user that only one test uses; its password can be changed on the server."""

    user: str
    password: str

    async def set_password(self, password: str) -> None:
        await set_temporary_password(self, password)


async def set_temporary_password(login: TempLogin, password: str) -> None:
    if VENDOR == "postgresql":
        from tests.support.drivers.admin import admin_query

        await admin_query(f"ALTER ROLE {login.user} PASSWORD '{password}'")
    elif VENDOR in ("mysql", "mariadb"):
        from tests.support.mysql_env import admin_query

        await admin_query(f"ALTER USER '{login.user}'@'%%' IDENTIFIED BY %s", (password,))
    else:
        from tests.support.oracle_admin import admin_connection

        async with admin_connection() as admin:
            await admin.execute(f'ALTER USER {login.user} IDENTIFIED BY "{password}"')
    login.password = password


def _new_name(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:10]}"


@asynccontextmanager
async def temporary_login(initial_password: str = "Aopw1Pass") -> AsyncGenerator[TempLogin]:
    if VENDOR == "postgresql":
        from tests.support.drivers.admin import admin_query

        user = _new_name("aopw_")
        await admin_query(f"DROP ROLE IF EXISTS {user}")
        await admin_query(f"CREATE ROLE {user} LOGIN PASSWORD '{initial_password}'")
        try:
            yield TempLogin(user, initial_password)
        finally:
            await admin_query(f"DROP ROLE IF EXISTS {user}")
        return
    if VENDOR in ("mysql", "mariadb"):
        from tests.support.e2e_server import _root_connection, grant_on_database_sql
        from tests.support.mysql_env import my_settings
        from tests.support.run_users import run_user_name, stale_run_users

        user = run_user_name("aopw_", time.time())
        database = my_settings()["NAME"]
        with contextlib.closing(_root_connection()) as root:
            cursor = root.cursor()
            cursor.execute("SELECT user FROM mysql.user WHERE user LIKE %s", ["aopw\\_%"])
            stale = stale_run_users([row[0] for row in cursor.fetchall()], "aopw_", time.time())
            for old in stale:
                cursor.execute("DROP USER IF EXISTS %s@'%%'", [old])
            cursor.execute("CREATE USER %s@'%%' IDENTIFIED BY %s", [user, initial_password])
            cursor.execute(grant_on_database_sql(database), [user])
        try:
            yield TempLogin(user, initial_password)
        finally:
            with contextlib.closing(_root_connection()) as root:
                root.cursor().execute("DROP USER IF EXISTS %s@'%%'", [user])
        return
    from tests.support.oracle_admin import admin_connection

    user = _new_name("AOPW_").upper()
    async with admin_connection() as admin:
        await admin.execute(f'CREATE USER {user} IDENTIFIED BY "{initial_password}"')
        await admin.execute(f"GRANT CREATE SESSION TO {user}")
    try:
        yield TempLogin(user, initial_password)
    finally:
        async with admin_connection() as admin:
            await admin.execute(f"DROP USER {user} CASCADE")


def _with_its_password_functions(driver: Any) -> Any:
    """``driver``, with every ``PasswordFunction`` it makes in ``driver.made``."""
    make = driver._password_function
    driver.made = []

    def recording(**kwargs: Any) -> Any:
        password = make(**kwargs)
        driver.made.extend(() if password is None else (password,))
        return password

    driver._password_function = recording
    return driver


def password_driver(
    *,
    alias: str = "default",
    login: TempLogin | None = None,
    password: Any = None,
    pool: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
    kill_on_cancel: bool = False,
) -> Any:
    """A driver of the configured backend whose password function is ``password``."""
    from django.db import connections

    settings = copy.deepcopy(dict(connections["default"].settings_dict))
    if login is not None:
        settings["USER"] = login.user
        settings["PASSWORD"] = login.password
    settings.update(overrides or {})
    if VENDOR == "postgresql":
        from asyncopation.drivers.postgresql import PostgresDriver

        if pool is not None:
            options = dict(settings.get("OPTIONS") or {})
            options["pool"] = pool
            settings["OPTIONS"] = options
        if password is not None:
            asyncopation = dict(settings.get("ASYNCOPATION") or {})
            asyncopation["password"] = password
            settings["ASYNCOPATION"] = asyncopation
        driver = PostgresDriver.from_settings(alias, settings, use_tz=True, time_zone="UTC")
        return _with_its_password_functions(driver)
    if VENDOR in ("mysql", "mariadb"):
        from asyncopation.drivers.mysql import MySQLDriver

        asyncopation = dict(settings.get("ASYNCOPATION") or {})
        if pool is not None:
            asyncopation["pool"] = pool
        if password is not None:
            asyncopation["password"] = password
        if kill_on_cancel:
            asyncopation["kill_on_cancel"] = True
        settings["ASYNCOPATION"] = asyncopation
        driver = MySQLDriver.from_settings(alias, settings, use_tz=True, time_zone="UTC")
        return _with_its_password_functions(driver)
    from asyncopation.drivers.oracle import OracleDriver

    asyncopation = dict(settings.get("ASYNCOPATION") or {})
    if pool is not None:
        asyncopation["pool"] = pool
    if password is not None:
        asyncopation["password"] = password
    settings["ASYNCOPATION"] = asyncopation
    return OracleDriver.from_settings(alias, settings, use_tz=True)


@asynccontextmanager
async def opened_password_driver(**kwargs: Any) -> AsyncGenerator[Any]:
    driver = password_driver(**kwargs)
    await driver.open()
    try:
        yield driver
    finally:
        await driver.close()


@asynccontextmanager
async def password_environment(
    *,
    password: Any = None,
    overrides: dict[str, Any] | None = None,
    pool: dict[str, Any] | None = None,
) -> AsyncGenerator[dict[str, Any]]:
    """Configure the default alias of the live database with a password function."""
    from django.db import connections

    from asyncopation.connection import configure
    from tests.support.lifecycle.checks import teardown_lifecycle

    settings = copy.deepcopy(dict(connections.settings))
    entry = settings["default"]
    entry.update(overrides or {})
    asyncopation = dict(entry.get("ASYNCOPATION") or {})
    if password is not None:
        asyncopation["password"] = password
    if pool is not None:
        if VENDOR == "postgresql":
            options = dict(entry.get("OPTIONS") or {})
            options["pool"] = pool
            entry["OPTIONS"] = options
        else:
            asyncopation["pool"] = pool
    entry["ASYNCOPATION"] = asyncopation
    with mock.patch.dict(connections.__dict__, {"settings": settings}):
        configure()
        try:
            yield entry
        finally:
            await teardown_lifecycle()


async def setup_error(aliases: list[str]) -> BaseException | None:
    from asyncopation import setup

    try:
        await setup(aliases)
    except Exception as exc:
        return exc
    return None


async def raise_close_error() -> None:
    raise RuntimeError("close failed")


async def close_after_stored_error(
    *,
    login: TempLogin,
    recorder: RecordingPassword,
    expected: BaseException,
) -> tuple[BaseException | None, BaseException | None]:
    """Store a password error in the pool, make ``pool.close`` fail, and report what close left."""
    opened = opened_password_driver(
        login=login,
        password=recorder,
        overrides={"PASSWORD": "wrong-static-password"},
        pool={"min_size": 0, "max_size": 2, "timeout": 0.3},
    )
    driver = await opened.__aenter__()
    raised: BaseException | None = None
    after: BaseException | None = None
    pool: Any = None
    try:
        async with driver.connection() as first:
            from tests.support.bare_select import SELECT_1

            await first.fetch_all(SELECT_1, None)
            recorder.error = expected
            await borrow_error(driver)
            pool = driver._pool
            with mock.patch.object(pool, "close", raise_close_error):
                try:
                    await driver.close()
                except Exception as exc:
                    raised = exc
            after = stored_password_error(driver)
    finally:
        if pool is not None:
            await pool.close()
        await opened.__aexit__(None, None, None)
    return raised, after


async def open_driver_error(driver: Any) -> tuple[BaseException | None, bool]:
    """Open ``driver``; the error it raises (if one) and whether the driver calls it a disconnect."""
    error: BaseException | None = None
    try:
        await driver.open()
    except Exception as exc:
        error = exc
    disconnect = False if error is None else driver.is_disconnect(error)
    return error, disconnect


@dataclass(frozen=True)
class BorrowOutcome:
    error: BaseException | None
    disconnect: bool


async def borrow_error(driver: Any) -> BorrowOutcome:
    """One borrow and its SELECT 1, or the error it raised."""
    from tests.support.bare_select import SELECT_1

    error: BaseException | None = None
    try:
        async with driver.connection() as connection:
            await connection.fetch_all(SELECT_1, None)
    except Exception as exc:
        error = exc
    disconnect = error is not None and driver.is_disconnect(error)
    return BorrowOutcome(error, disconnect)


@dataclass(frozen=True)
class BorrowRetry:
    rows: list[tuple[Any, ...]] | None
    error: BaseException | None
    attempts: int


async def borrow_until_success(driver: Any, *, within: float = 5.0) -> BorrowRetry:
    """Keep borrowing (after a timeout or a background retry) until one SELECT works."""
    from tests.support.bare_select import SELECT_1

    attempts = 0
    last: BaseException | None = None
    try:
        async with asyncio.timeout(within):
            while True:
                attempts += 1
                try:
                    async with driver.connection() as connection:
                        rows = await connection.fetch_all(SELECT_1, None)
                except Exception as exc:
                    last = exc
                    await asyncio.sleep(0.05)
                else:
                    return BorrowRetry(rows, None, attempts)
    except TimeoutError:
        return BorrowRetry(None, last, attempts)


async def borrow_twice_for_growth(
    driver: Any, login: TempLogin, recorder: RecordingPassword, password: str
) -> None:
    """Hold one connection, change the password on the server, then borrow a second one."""
    from tests.support.bare_select import SELECT_1

    async with driver.connection() as first:
        await first.fetch_all(SELECT_1, None)
        await login.set_password(password)
        recorder.password = password
        async with driver.connection() as second:
            await second.fetch_all(SELECT_1, None)


async def borrow_once(driver: Any) -> None:
    from tests.support.bare_select import SELECT_1

    async with driver.connection() as connection:
        await connection.fetch_all(SELECT_1, None)


@dataclass(frozen=True)
class CancelOutcome:
    cancelled: bool
    stats: Any
    function_cancelled: bool
    retry_rows: list[tuple[Any, ...]] | None
    retry_error: BaseException | None


async def cancel_password_call(driver: Any, recorder: RecordingPassword) -> CancelOutcome:
    from tests.support.aio import wait_while_running

    recorder.hang = True
    recorder.started.clear()
    recorder.cancelled.clear()
    task = asyncio.create_task(borrow_once(driver))

    async def started() -> bool:
        return recorder.started.is_set()

    await wait_while_running(task, started, within=5.0)
    task.cancel()
    await asyncio.wait([task])
    cancelled = task.cancelled()
    stats = driver.pool_stats()
    function_cancelled = recorder.cancelled.is_set()
    recorder.hang = False
    retry = await borrow_until_success(driver, within=5.0)
    return CancelOutcome(cancelled, stats, function_cancelled, retry.rows, retry.error)


async def open_error_while_handling(driver: Any) -> tuple[BaseException | None, bool]:
    """Open the driver while the caller handles an exception of its own."""
    try:
        raise KeyError("the caller's own")
    except KeyError:
        return await open_driver_error(driver)


@dataclass(frozen=True)
class HangBorrowOutcome:
    error: BaseException | None
    cause: BaseException | None
    elapsed: float
    function_cancelled: bool
    retry_rows: list[tuple[Any, ...]] | None
    retry_error: BaseException | None
    stored: BaseException | None


async def hang_borrow_and_recover(
    timeout: float = 0.3,  # noqa: ASYNC109
) -> HangBorrowOutcome:
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        async with (
            opened_password_driver(
                login=login,
                password=recorder,
                overrides={"PASSWORD": "wrong-static-password"},
                pool={"min_size": 0, "max_size": 2, "timeout": timeout},
            ) as driver,
            driver.connection() as first,
        ):
            from tests.support.bare_select import SELECT_1

            await first.fetch_all(SELECT_1, None)
            recorder.hang = True
            started = time.monotonic()
            outcome = await borrow_error(driver)
            elapsed = time.monotonic() - started
            recorder.hang = False
            retry = await borrow_until_success(driver, within=5.0)
            stored = stored_password_error(driver)
    error = outcome.error
    cause = None if error is None else error.__cause__
    return HangBorrowOutcome(
        error,
        cause,
        elapsed,
        recorder.cancelled.is_set(),
        retry.rows,
        retry.error,
        stored,
    )


class _FrameMarker:
    __slots__ = ("__weakref__",)


async def _raise_timeout_password(alias: str) -> str:
    raise TimeoutError("inner")


async def _password_timeout_in_frame(refs: list[Any]) -> None:
    import weakref

    from asyncopation.drivers.passwords import PasswordCallError, PasswordFunction

    marker = _FrameMarker()
    refs.append(weakref.ref(marker))
    password = PasswordFunction("default", _raise_timeout_password, 1.0, remember=False)
    with contextlib.suppress(PasswordCallError):
        await password()


async def password_timeout_keeps_frames() -> bool:
    import gc

    refs: list[Any] = []
    gc.collect()
    gc.disable()
    try:
        await _password_timeout_in_frame(refs)
        await asyncio.sleep(0)
        return refs[0]() is not None
    finally:
        gc.enable()
        gc.collect()


@dataclass(frozen=True)
class CancelBorrowOutcome:
    cancelled: bool
    function_cancelled: bool
    retry_rows: list[tuple[Any, ...]] | None
    retry_error: BaseException | None


async def cancel_borrow_password(driver: Any, recorder: RecordingPassword) -> CancelBorrowOutcome:
    """Cancel a PostgreSQL borrow whose pool worker is calling the password function."""
    from tests.support.aio import wait_until, wait_while_running

    recorder.hang = True
    recorder.started.clear()
    recorder.cancelled.clear()
    task = asyncio.create_task(borrow_once(driver))

    async def started() -> bool:
        return recorder.started.is_set()

    await wait_while_running(task, started, within=5.0)
    task.cancel()
    await asyncio.wait([task])
    cancelled = task.cancelled()

    async def stopped() -> bool:
        return recorder.cancelled.is_set()

    await wait_until(stopped, within=3.0)
    function_cancelled = recorder.cancelled.is_set()
    recorder.hang = False
    retry = await borrow_until_success(driver, within=5.0)
    return CancelBorrowOutcome(cancelled, function_cancelled, retry.rows, retry.error)


@dataclass(frozen=True)
class CancelOpenOutcome:
    cancelled: bool
    stats: Any
    function_cancelled: bool
    rows: list[tuple[Any, ...]] | None
    error: BaseException | None


async def cancel_open_call(driver: Any, recorder: RecordingPassword) -> CancelOpenOutcome:
    from tests.support.aio import wait_while_running
    from tests.support.bare_select import SELECT_1

    recorder.hang = True
    recorder.started.clear()
    recorder.cancelled.clear()
    task = asyncio.create_task(driver.open())

    async def started() -> bool:
        return recorder.started.is_set()

    await wait_while_running(task, started, within=5.0)
    task.cancel()
    await asyncio.wait([task])
    cancelled = task.cancelled()
    stats = driver.pool_stats()
    function_cancelled = recorder.cancelled.is_set()
    recorder.hang = False
    rows = None
    error = None
    try:
        await driver.open()
        async with driver.connection() as connection:
            rows = await connection.fetch_all(SELECT_1, None)
    except Exception as exc:
        error = exc
    finally:
        await driver.close()
    return CancelOpenOutcome(cancelled, stats, function_cancelled, rows, error)


def stored_password_error(driver: Any) -> BaseException | None:
    """The last error kept by a caller of the password function that ``password_driver()``'s driver
    has made, also while it opens and after it was closed (None when none keeps one)."""
    return next(
        (made.last_error for made in getattr(driver, "made", ()) if made.last_error is not None),
        None,
    )


def shorten_pool_wait(monkeypatch: Any, seconds: float = 0.2) -> None:
    """Make the PostgreSQL pool startup deadline ``seconds`` in a test."""
    from asyncopation.drivers.postgresql import driver as driver_module

    monkeypatch.setattr(driver_module, "_STARTUP_TIMEOUT", seconds)


def shorten_pool_shutdown(monkeypatch: Any, seconds: float = 0.05) -> None:
    """Make psycopg_pool's ``close()`` wait at most ``seconds`` in a test."""
    from psycopg_pool import AsyncConnectionPool

    original = AsyncConnectionPool.close

    async def close(self: Any, timeout: float = 5.0) -> None:  # noqa: ASYNC109
        await original(self, timeout=min(timeout, seconds))

    monkeypatch.setattr(AsyncConnectionPool, "close", close)


@dataclass(frozen=True)
class HangingPoolOpenOutcome:
    error: BaseException | None
    cause: BaseException | None
    named_timeout: BaseException | None
    stored_during: BaseException | None
    stored_after: BaseException | None
    elapsed: float


async def hang_pool_open_and_release(
    monkeypatch: Any,
    *,
    wait: float = 0.2,
    timeout: float = 12.0,  # noqa: ASYNC109
) -> HangingPoolOpenOutcome:
    """A later PostgreSQL initial connection hangs: open times out, then the call fails late."""
    from tests.support.aio import wait_until

    shorten_pool_wait(monkeypatch, wait)
    shorten_pool_shutdown(monkeypatch, 0.05)
    expected = ValueError("the token service failed late")
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        recorder.hang_from_call = 2
        recorder.fail_from_call = 2
        recorder.error = expected
        driver = password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 1, "max_size": 1, "timeout": timeout},
        )
        started = time.monotonic()
        error, _disconnect = await open_driver_error(driver)
        elapsed = time.monotonic() - started
        stored_during = stored_password_error(driver)
        recorder.hang_from_call = None
        recorder.release.set()

        async def callback_finished() -> bool:
            return recorder.finished_calls >= 2

        await wait_until(callback_finished, within=2.0)
        await asyncio.sleep(0)
        stored_after = stored_password_error(driver)
        await driver.close()
    cause = None if error is None else error.__cause__
    named_timeout = None if cause is None else cause.__cause__
    return HangingPoolOpenOutcome(error, cause, named_timeout, stored_during, stored_after, elapsed)


@dataclass(frozen=True)
class PartialWarmupOutcome:
    error: BaseException | None
    calls: list[str]
    sessions: int


async def failed_partial_warmup() -> PartialWarmupOutcome:
    """The second pool member fails after the first authenticated one was opened."""
    from tests.support.mysql_env import poll_server
    from tests.support.mysql_kill_live import sessions_of

    expected = ValueError("the token service did not answer")
    async with temporary_login("Aopw1Pass") as login:
        recorder = RecordingPassword(login.password)
        recorder.error = expected
        recorder.fail_from_call = 3
        driver = password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 2, "max_size": 2, "timeout": 2},
        )
        error, _disconnect = await open_driver_error(driver)

        async def gone() -> bool:
            return await sessions_of(login.user) == 0

        with contextlib.suppress(TimeoutError):
            await poll_server(gone, within=5.0)
        sessions = await sessions_of(login.user)
        await driver.close()
    return PartialWarmupOutcome(error, list(recorder.calls), sessions)


@dataclass(frozen=True)
class CancelledPartialWarmupOutcome:
    cancelled: bool
    function_cancelled: bool
    sessions: int


async def cancel_partial_warmup() -> CancelledPartialWarmupOutcome:
    """Cancel open() while the second initial pool connection waits for the function."""
    from tests.support.aio import wait_while_running
    from tests.support.mysql_env import poll_server
    from tests.support.mysql_kill_live import sessions_of

    async with temporary_login("Aopw1Pass") as login:
        recorder = RecordingPassword(login.password)
        recorder.hang_from_call = 3
        driver = password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 2, "max_size": 2, "timeout": 2},
        )
        task = asyncio.create_task(driver.open())

        async def hanging() -> bool:
            return recorder.hang_started.is_set()

        await wait_while_running(task, hanging, within=3.0)
        task.cancel()
        await asyncio.wait([task])
        cancelled = task.cancelled()
        function_cancelled = recorder.cancelled.is_set()

        async def gone() -> bool:
            return await sessions_of(login.user) == 0

        with contextlib.suppress(TimeoutError):
            await poll_server(gone, within=5.0)
        sessions = await sessions_of(login.user)
        await driver.close()
    return CancelledPartialWarmupOutcome(cancelled, function_cancelled, sessions)


@dataclass(frozen=True)
class CleanupCancelledOutcome:
    cancelled: bool
    still_draining: bool
    sessions: int


async def cancel_partial_warmup_cleanup() -> CleanupCancelledOutcome:
    """Cancel open() while cleanup of a failed warm-up is still closing the opened sessions."""
    import asyncmy.pool

    from tests.support.aio import wait_while_running
    from tests.support.mysql_env import poll_server
    from tests.support.mysql_kill_live import sessions_of

    expected = ValueError("the token service did not answer")
    original_wait_closed = asyncmy.pool.Pool.wait_closed
    cleanup_started = asyncio.Event()
    release = asyncio.Event()

    async def wait_closed(pool: Any) -> None:
        cleanup_started.set()
        await release.wait()
        await original_wait_closed(pool)

    async with temporary_login("Aopw1Pass") as login:
        recorder = RecordingPassword(login.password)
        recorder.error = expected
        recorder.fail_from_call = 4
        driver = password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 3, "max_size": 3, "timeout": 2},
        )
        with mock.patch.object(asyncmy.pool.Pool, "wait_closed", wait_closed):
            task = asyncio.create_task(driver.open())

            async def draining() -> bool:
                return cleanup_started.is_set()

            await wait_while_running(task, draining, within=3.0)
            task.cancel()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            still_draining = not task.done()
            release.set()
            await asyncio.wait([task])
            cancelled = task.cancelled()

        async def gone() -> bool:
            return await sessions_of(login.user) == 0

        with contextlib.suppress(TimeoutError):
            await poll_server(gone, within=5.0)
        sessions = await sessions_of(login.user)
        await driver.close()
    return CleanupCancelledOutcome(cancelled, still_draining, sessions)


async def marked_password_error(message: str) -> BaseException:
    """A password error with ``message`` as produced by ``PasswordFunction`` (marked safe)."""
    from asyncopation.drivers.passwords import (
        PasswordCallError,
        PasswordFunction,
        password_error,
    )

    async def fail(alias: str) -> str:
        raise ValueError(message)

    password = PasswordFunction("default", fail, 1.0)
    try:
        await password()
    except PasswordCallError as caught:
        original = password_error(caught)
        assert original is not None
        return original
    raise AssertionError("PasswordFunction did not raise")


def traceback_names(error: BaseException) -> list[str]:
    names: list[str] = []
    tb = error.__traceback__
    while tb is not None:
        names.append(tb.tb_frame.f_code.co_name)
        tb = tb.tb_next
    return names


@dataclass(frozen=True)
class FirstHangOutcome:
    error: BaseException | None
    cause: BaseException | None
    disconnect: bool
    stored: BaseException | None


async def hang_first_connection() -> FirstHangOutcome:
    """The first connection of open() hangs until its timeout."""
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        recorder.hang = True
        driver = password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 0, "max_size": 1, "timeout": 0.3},
        )
        error, disconnect = await open_driver_error(driver)
        recorder.hang = False
        stored = stored_password_error(driver)
        await driver.close()
    cause = None if error is None else error.__cause__
    return FirstHangOutcome(error, cause, disconnect, stored)


@dataclass(frozen=True)
class CleanupRaceOutcome:
    error: BaseException | None
    cause: BaseException | None
    named_timeout: BaseException | None
    stored: BaseException | None


async def hang_pool_open_released_during_close(
    monkeypatch: Any, *, fail: bool
) -> CleanupRaceOutcome:
    """The pool startup deadline expires while a call hangs; it finishes while cleanup closes."""
    from psycopg_pool import AsyncConnectionPool

    from tests.support.aio import wait_until

    shorten_pool_wait(monkeypatch, 0.2)
    original_close = AsyncConnectionPool.close
    expected = ValueError("the token service failed during cleanup")
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        recorder.hang_from_call = 2
        if fail:
            recorder.error = expected
            recorder.fail_from_call = 2

        async def close(pool: Any, timeout: float = 5.0) -> None:  # noqa: ASYNC109
            recorder.hang_from_call = None
            recorder.release.set()
            await original_close(pool, timeout=min(timeout, 0.05))

        monkeypatch.setattr(AsyncConnectionPool, "close", close)
        driver = password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 1, "max_size": 1, "timeout": 12},
        )
        error, _disconnect = await open_driver_error(driver)

        async def callback_finished() -> bool:
            return recorder.finished_calls >= 2

        await wait_until(callback_finished, within=2.0)
        await asyncio.sleep(0.05)
        stored = stored_password_error(driver)
        await driver.close()
    cause = None if error is None else error.__cause__
    named_timeout = None if cause is None else cause.__cause__
    return CleanupRaceOutcome(error, cause, named_timeout, stored)


@dataclass(frozen=True)
class DoubleCancelOutcome:
    stored_before: BaseException | None
    stored_after: BaseException | None
    cancelled: bool


async def cancel_postgres_open_twice(monkeypatch: Any) -> DoubleCancelOutcome:
    """Cancel PostgreSQL open(), then cancel again while its pool close waits."""
    from psycopg_pool import AsyncConnectionPool

    from tests.support.aio import wait_while_running

    expected = ValueError("stored before the cancels")
    close_started = asyncio.Event()
    release = asyncio.Event()
    original_close = AsyncConnectionPool.close

    async def close(pool: Any, timeout: float = 5.0) -> None:  # noqa: ASYNC109
        close_started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await asyncio.shield(original_close(pool, timeout=min(timeout, 0.05)))
            raise
        await original_close(pool, timeout=min(timeout, 0.05))

    monkeypatch.setattr(AsyncConnectionPool, "close", close)
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        recorder.error = expected
        recorder.fail_from_call = 2
        driver = password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 1, "max_size": 1, "timeout": 12},
        )
        task = asyncio.create_task(driver.open())

        async def stored() -> bool:
            return stored_password_error(driver) is expected

        await wait_while_running(task, stored, within=2.0)
        stored_before = stored_password_error(driver)
        task.cancel()

        async def closing() -> bool:
            return close_started.is_set()

        await wait_while_running(task, closing, within=2.0)
        task.cancel()
        release.set()
        await asyncio.wait([task])
        stored_after = stored_password_error(driver)
        cancelled = task.cancelled()
    return DoubleCancelOutcome(stored_before, stored_after, cancelled)


@dataclass(frozen=True)
class WarmupFailureOutcome:
    error: BaseException | None
    cause: BaseException | None
    same_object: bool
    disconnect: bool
    stored: BaseException | None


async def warmup_password_failure(
    *, expected: BaseException | None = None, hang: bool = False
) -> WarmupFailureOutcome:
    """A later MySQL/MariaDB min_size connection fails or hangs during warm-up."""
    from tests.support.aio import wait_until

    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        if hang:
            recorder.hang_from_call = 3
        else:
            recorder.error = expected
            recorder.fail_from_call = 3
        driver = password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 2, "max_size": 2, "timeout": 0.3},
        )
        error, disconnect = await open_driver_error(driver)
        if hang:
            recorder.hang_from_call = None
            recorder.release.set()

            async def finished() -> bool:
                return recorder.finished_calls >= 3

            await wait_until(finished, within=2.0)
        stored = stored_password_error(driver)
        await driver.close()
    cause = None if error is None else error.__cause__
    return WarmupFailureOutcome(error, cause, error is expected, disconnect, stored)


@dataclass(frozen=True)
class PostgresCleanupOutcome:
    cancelled: bool
    before_cancel: int
    sessions: int


async def cancel_postgres_startup_cleanup(monkeypatch: Any) -> PostgresCleanupOutcome:
    """Cancel PostgreSQL open() twice while its close is detaching idle sessions and waiting."""
    from psycopg_pool import AsyncConnectionPool

    from tests.support.aio import wait_until, wait_while_running
    from tests.support.drivers.admin import admin_scalar
    from tests.support.live_backend import poll_server

    original_close = AsyncConnectionPool.close
    original_add = AsyncConnectionPool._add_to_pool
    close_started = asyncio.Event()
    idle_published = asyncio.Event()

    async def close(pool: Any, timeout: float = 5.0) -> None:  # noqa: ASYNC109
        close_started.set()
        await original_close(pool, timeout=min(timeout, 0.2))

    async def add_to_pool(pool: Any, conn: Any) -> None:
        await original_add(pool, conn)
        if conn in pool._pool:
            idle_published.set()

    monkeypatch.setattr(AsyncConnectionPool, "close", close)
    monkeypatch.setattr(AsyncConnectionPool, "_add_to_pool", add_to_pool)
    async with temporary_login() as login:
        recorder = RecordingPassword(login.password)
        recorder.hang_from_call = 3
        driver = password_driver(
            login=login,
            password=recorder,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 2, "max_size": 2, "timeout": 12},
        )
        task = asyncio.create_task(driver.open())

        async def hanging() -> bool:
            return recorder.hang_started.is_set()

        await wait_while_running(task, hanging, within=3.0)

        async def published() -> bool:
            return idle_published.is_set()

        await wait_while_running(task, published, within=3.0)

        async def sessions() -> Any:
            return await admin_scalar(
                "SELECT count(*) FROM pg_stat_activity WHERE usename = %s", (login.user,)
            )

        before_cancel = await sessions()
        task.cancel()

        async def closing() -> bool:
            return close_started.is_set()

        await wait_while_running(task, closing, within=3.0)
        task.cancel()
        await asyncio.wait([task])
        cancelled = task.cancelled()

        async def gone() -> bool:
            return await sessions() == 0

        with contextlib.suppress(TimeoutError):
            await poll_server(gone, within=5.0)
        count = await sessions()

        recorder.hang_from_call = None
        recorder.error = ValueError("late failure")
        recorder.fail_from_call = 3
        recorder.release.set()

        async def finished() -> bool:
            return recorder.finished_calls >= 3

        await wait_until(finished, within=2.0)
        await asyncio.sleep(0.05)
    return PostgresCleanupOutcome(cancelled, before_cancel, count)


@dataclass(frozen=True)
class TimeoutCauseFacts:
    stored: BaseException | None
    startup_with_stored: BaseException | None
    borrow_with_stored: BaseException | None
    startup_without_stored: BaseException | None
    borrow_without_stored: BaseException | None


async def timeout_cause_facts() -> TimeoutCauseFacts:
    """The startup and borrow timeout causes with and without a stored error."""
    from asyncopation.drivers.passwords import PasswordCallError, PasswordFunction

    async def call(password: Any) -> None:
        with contextlib.suppress(PasswordCallError):
            await password()

    async def running(password: Any, recorder: RecordingPassword) -> asyncio.Task[None]:
        recorder.started.clear()
        task = asyncio.create_task(call(password))
        await recorder.started.wait()
        return task

    recorder = RecordingPassword("pw")
    recorder.error = PermissionError("credentials revoked")
    password = PasswordFunction("default", recorder, 2.0)
    with contextlib.suppress(PasswordCallError):
        await password()
    stored = password.last_error
    recorder.hang = True
    first = await running(password, recorder)
    startup_with_stored = password.startup_timeout_cause(0.3)
    borrow_with_stored = password.borrow_timeout_cause()
    first.cancel()
    await asyncio.wait([first])

    recorder2 = RecordingPassword("pw")
    recorder2.hang = True
    password2 = PasswordFunction("default", recorder2, 0.5)
    second = await running(password2, recorder2)
    startup_without_stored = password2.startup_timeout_cause(0.4)
    borrow_without_stored = password2.borrow_timeout_cause()
    second.cancel()
    await asyncio.wait([second])
    return TimeoutCauseFacts(
        stored,
        startup_with_stored,
        borrow_with_stored,
        startup_without_stored,
        borrow_without_stored,
    )


async def late_error_during_failed_startup_close() -> BaseException | None:
    """A callback error remembered while a failed PostgreSQL startup closes is forgotten after."""
    from asyncopation.drivers.passwords import PasswordFunction
    from asyncopation.drivers.postgresql import driver as driver_module

    async def fail(alias: str) -> str:
        raise OSError("unused")

    password = PasswordFunction("default", fail, 1.0)
    late = OSError("late failure")

    class Pool:
        async def close(self) -> None:
            password._remember(late, password._generation)

    pool: Any = Pool()
    await driver_module._close_failed_pool(pool, password)
    return password.last_error


class FailingThenHangingPassword:
    """A password function: probe succeeds, next call fails, later calls hang until released."""

    def __init__(self, password: str, error: BaseException) -> None:
        self.password = password
        self.error = error
        self.calls: list[str] = []
        self.release = asyncio.Event()
        self.finished_calls = 0

    async def __call__(self, alias: str) -> str:
        self.calls.append(alias)
        try:
            if len(self.calls) == 1:
                return self.password
            if len(self.calls) == 2:
                raise self.error
            await self.release.wait()
            raise RuntimeError("late failure")
        finally:
            self.finished_calls += 1


@dataclass(frozen=True)
class BorrowCauseOutcome:
    error: BaseException | None
    cause: BaseException | None
    chain: BaseException | None


async def borrow_timeout_with_stored_error() -> BorrowCauseOutcome:
    """A PostgreSQL borrow times out while a retry runs after a stored provider failure."""
    from tests.support.aio import wait_until

    expected = PermissionError("credentials revoked")
    inner = FailingThenHangingPassword("pw", expected)
    async with temporary_login() as login:
        inner.password = login.password
        async with opened_password_driver(
            login=login,
            password=inner,
            overrides={"PASSWORD": "wrong-static-password"},
            pool={"min_size": 0, "max_size": 1, "timeout": 0.5},
        ) as driver:
            outcome = await borrow_error(driver)
            inner.release.set()

            async def finished() -> bool:
                return inner.finished_calls >= 3

            await wait_until(finished, within=2.0)
    error = outcome.error
    cause = None if error is None else error.__cause__
    chain = None if cause is None else cause.__cause__
    return BorrowCauseOutcome(error, cause, chain)


async def marked_exception(error: BaseException) -> BaseException:
    """Run ``error`` through ``PasswordFunction`` so it carries the password-error marker."""
    from asyncopation.drivers.passwords import PasswordCallError, PasswordFunction

    async def fail(alias: str) -> str:
        raise error

    password = PasswordFunction("default", fail, 1.0)
    try:
        await password()
    except PasswordCallError:
        return error
    raise AssertionError("PasswordFunction did not raise")


class UnprintablePasswordError(Exception):
    """A password error whose str and repr raise."""

    def __str__(self) -> str:
        raise RuntimeError("no str")

    def __repr__(self) -> str:
        raise RuntimeError("no repr")


def plain_make_log_record(dictionary: dict[str, Any]) -> logging.LogRecord:
    """A stand-in for another library replacing logging.makeLogRecord."""
    record = logging.LogRecord("", 0, "", 0, "", (), None)
    record.__dict__.update(dictionary)
    return record


def replace_make_log_record() -> None:
    logging.makeLogRecord = cast(Any, plain_make_log_record)


def overlapping_password_error() -> BaseException:
    """A wrapper whose truncated message overlaps the password error it wraps."""
    inner = ValueError("SECRET-first-part-second-part")
    outer = RuntimeError(f"login: {str(inner)[:12]}")
    outer.__cause__ = inner
    return outer


class BadMapping(Mapping[str, Any]):
    """A mapping whose iteration raises, to test guards around logging traversals."""

    def __getitem__(self, key: str) -> Any:
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        raise RuntimeError("keys failed")

    def __len__(self) -> int:
        return 0

    def keys(self) -> Any:
        raise RuntimeError("keys failed")

    def values(self) -> Any:
        raise RuntimeError("values failed")


class ArgsNoneError(Exception):
    """An ordinary exception whose args attribute is None."""

    def __init__(self) -> None:
        self.__dict__["args"] = None


def lazy_object_that_raises() -> Any:
    """A SimpleLazyObject whose evaluation raises."""
    from django.utils.functional import SimpleLazyObject

    def fail() -> str:
        raise RuntimeError("lazy evaluated")

    return SimpleLazyObject(fail)


class RaisingGetattrError(Exception):
    """An ordinary exception whose attribute access can raise."""

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError("getattr failed")


def deeply_nested(value: Any, depth: int) -> Any:
    for _ in range(depth):
        value = [value]
    return value


async def stale_cancelled_password_call() -> tuple[BaseException | None, int]:
    """Run PasswordFunction in a task that swallowed one cancellation first."""
    from asyncopation.drivers.passwords import PasswordFunction

    async def provider(alias: str) -> str:
        future = asyncio.get_running_loop().create_future()
        future.cancel("provider-secret")
        await future
        return "pw"

    password = PasswordFunction("default", provider, timeout=1.0)
    started = asyncio.Event()

    async def run() -> BaseException | None:
        started.set()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(60)
        try:
            await password()
        except BaseException as exc:
            return exc
        return None

    task = asyncio.create_task(run())
    await started.wait()
    task.cancel()
    result = await task
    return result, task.cancelling()


def counting_lazy_object(calls: list[int]) -> Any:
    """A SimpleLazyObject that records when its loader runs."""
    from django.utils.functional import SimpleLazyObject

    def load() -> str:
        calls.append(1)
        return "loaded"

    return SimpleLazyObject(load)


async def pending_cancelled_password_call() -> BaseException | None:
    """Call PasswordFunction immediately after cancelling the current task."""
    from asyncopation.drivers.passwords import PasswordFunction

    task = asyncio.current_task()
    assert task is not None
    task.cancel()
    try:
        await PasswordFunction("default", RecordingPassword("pw"), timeout=1.0)()
    except BaseException as exc:
        task.uncancel()
        return exc
    return None


class CountingSequence(Sequence[Any]):
    """A Sequence whose iteration is counted; iterating it has a side effect like Django's Page."""

    def __init__(self, items: list[Any]) -> None:
        self.items = items
        self.iterations = 0

    def __getitem__(self, index: int | slice) -> Any:
        return self.items[index]

    def __len__(self) -> int:
        return len(self.items)

    def __iter__(self) -> Iterator[Any]:
        self.iterations += 1
        return iter(self.items)

"""Vocabulary, settings, driver factories and the admin connection for driver tests.

The PostgreSQL driver is imported lazily so that modules which only need the vocabulary (unit
tests) import without it.
"""

from __future__ import annotations

import asyncio
import copy
import time
import uuid
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

import psycopg
import pytest
from django.db import connections

from asyncopation.drivers.base import PoolStats
from harness.settings import DIRECT_PORT, PROXY, VENDOR
from tests.support.aio import wait_until

POSTGRES_ONLY = pytest.mark.skipif(VENDOR != "postgresql", reason="PostgreSQL driver tests")

RUN_ID = uuid.uuid4().hex[:8]  # global DB object names carry it: concurrent checkouts share a DB
SCRATCH_TABLE = f"asyncopation_scratch_{RUN_ID}"
DEFERRED_TABLE = f"asyncopation_deferred_{RUN_ID}"
SCRATCH_DDL = (
    "id serial PRIMARY KEY, name text NOT NULL UNIQUE, "
    "qty integer NOT NULL DEFAULT 0 CHECK (qty >= 0)"
)
SLOW_COMMIT_FUNCTION = f"asyncopation_slow_commit_{RUN_ID}"

type Row = tuple[Any, ...]


# --------------------------------------------------------------------------- vocabulary
@dataclass(frozen=True)
class TzCase:
    """One cell of the USE_TZ / TIME_ZONE matrix (ADR-0003 validation)."""

    use_tz: bool
    db_time_zone: str | None  # DATABASES[alias]["TIME_ZONE"]
    settings_time_zone: str  # settings.TIME_ZONE

    @property
    def time_zone(self) -> str:
        """The connection time zone as Django's `DatabaseWrapper.timezone_name` computes it."""
        if not self.use_tz:
            return self.settings_time_zone
        return self.db_time_zone or "UTC"


UTC_CASE = TzCase(True, None, "UTC")


@dataclass(frozen=True)
class Binding:
    """`server_side_binding` OPTIONS variant."""

    options: dict[str, Any]
    server_side: bool


# --------------------------------------------------------------------------- settings, drivers
def pg_settings(
    *,
    options: dict[str, Any] | None = None,
    pool: dict[str, Any] | None = None,
    db_time_zone: str | None = None,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A Django DATABASES entry for the test database, with OPTIONS merged."""
    settings_dict = copy.deepcopy(dict(connections["default"].settings_dict))
    merged = {**settings_dict.get("OPTIONS", {}), **(options or {})}
    if pool is not None:
        merged["pool"] = pool
    settings_dict["OPTIONS"] = merged
    settings_dict["TIME_ZONE"] = db_time_zone
    settings_dict.update(overrides or {})
    return settings_dict


def build_driver(
    *,
    case: TzCase = UTC_CASE,
    options: dict[str, Any] | None = None,
    pool: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
    register_contrib_types: bool | None = None,
) -> Any:
    """A `PostgresDriver` that is not opened yet.

    `register_contrib_types=None` keeps the driver's default (off); `True` / `False` pass the
    keyword explicitly (what `engines` derives from `django.contrib.postgres` being installed).
    """
    from asyncopation.drivers.postgresql import PostgresDriver

    settings_dict = pg_settings(
        options=options, pool=pool, db_time_zone=case.db_time_zone, overrides=overrides
    )
    extra = (
        {} if register_contrib_types is None else {"register_contrib_types": register_contrib_types}
    )
    return PostgresDriver.from_settings(
        "default", settings_dict, use_tz=case.use_tz, time_zone=case.settings_time_zone, **extra
    )


@asynccontextmanager
async def open_driver(
    *,
    case: TzCase = UTC_CASE,
    options: dict[str, Any] | None = None,
    pool: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
    register_contrib_types: bool | None = None,
) -> AsyncGenerator[Any]:
    driver = build_driver(
        case=case,
        options=options,
        pool=pool,
        overrides=overrides,
        register_contrib_types=register_contrib_types,
    )
    await driver.open()
    try:
        yield driver
    finally:
        await driver.close()


def login_overrides(user: str, password: str) -> dict[str, Any]:
    return {"USER": user, "PASSWORD": password}


# --------------------------------------------------------------------------- admin connection
def direct_connection_params(dbname: str | None = None) -> dict[str, Any]:
    """Connection keywords for the database server itself: the alias' settings, except that the
    port is the server's own while the alias goes through a proxy (issue #89). Server-side
    observation and DDL use it: PgBouncer refuses the `options` startup parameter, and
    `pg_stat_activity` is the server's view either way."""
    cfg = connections["default"].settings_dict
    return {
        "dbname": dbname or cfg["NAME"],
        "user": cfg["USER"],
        "password": cfg["PASSWORD"],
        "host": cfg["HOST"],
        "port": cfg["PORT"] if PROXY is None else DIRECT_PORT,
    }


# The admin connection of the polling loop running in this task (`admin_session`), if any.
_POLLING_ADMIN: ContextVar[psycopg.AsyncConnection[Any] | None] = ContextVar(
    "pg_polling_admin", default=None
)


async def _admin_connect() -> psycopg.AsyncConnection[Any]:
    """A direct autocommit connection to the database server (never through a proxy, issue #89)."""
    return await psycopg.AsyncConnection.connect(
        **direct_connection_params(), options="-c lock_timeout=5s", autocommit=True
    )


@asynccontextmanager
async def admin_session() -> AsyncGenerator[None]:
    """Every admin statement of this task runs on ONE connection while active (a polling loop:
    a new TCP connection per 50 ms poll runs out of local ports). A nested session gets a
    connection of its own (a timeout of the inner wait cancels the query it is in). Only for
    sequential polling: tasks started inside inherit the connection."""
    async with await _admin_connect() as admin:
        token = _POLLING_ADMIN.set(admin)
        try:
            yield
        finally:
            _POLLING_ADMIN.reset(token)


async def _run(admin: psycopg.AsyncConnection[Any], sql: str, params: Any) -> list[Row]:
    async with admin.cursor() as cursor:
        await cursor.execute(sql, params)  # ty: ignore[invalid-argument-type]
        if cursor.description is None:
            return []
        return [tuple(row) for row in await cursor.fetchall()]


async def admin_query(sql: str, params: Sequence[Any] | None = None) -> list[Row]:
    """Run one statement on a separate autocommit connection (rows, or [] without a result);
    inside `admin_session` on the session's connection."""
    polling = _POLLING_ADMIN.get()
    if polling is not None:
        return await _run(polling, sql, params)
    async with await _admin_connect() as admin:
        return await _run(admin, sql, params)


async def admin_scalar(sql: str, params: Sequence[Any] | None = None) -> Any:
    return (await admin_query(sql, params))[0][0]


async def create_scratch_table() -> str:
    await admin_query(f"DROP TABLE IF EXISTS {SCRATCH_TABLE}")
    await admin_query(f"CREATE TABLE {SCRATCH_TABLE} ({SCRATCH_DDL})")
    return SCRATCH_TABLE


async def drop_scratch_table() -> None:
    await admin_query(f"DROP TABLE IF EXISTS {SCRATCH_TABLE}")
    await admin_query(f"DROP FUNCTION IF EXISTS {SLOW_COMMIT_FUNCTION}()")


async def create_deferred_table() -> str:
    """A table whose unique constraint is checked at COMMIT (`DEFERRABLE INITIALLY DEFERRED`)."""
    await admin_query(f"DROP TABLE IF EXISTS {DEFERRED_TABLE}")
    await admin_query(
        f"CREATE TABLE {DEFERRED_TABLE} (id int UNIQUE DEFERRABLE INITIALLY DEFERRED)"
    )
    return DEFERRED_TABLE


async def drop_deferred_table() -> None:
    await admin_query(f"DROP TABLE IF EXISTS {DEFERRED_TABLE}")


async def install_slow_commit(table: str) -> None:
    """A deferred trigger that makes `COMMIT` of any insert into `table` sleep for a while."""
    await admin_query(
        f"CREATE FUNCTION {SLOW_COMMIT_FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN PERFORM pg_sleep(10); RETURN NULL; END $$"
    )
    await admin_query(
        f"CREATE CONSTRAINT TRIGGER slow_commit AFTER INSERT ON {table} "
        f"DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION {SLOW_COMMIT_FUNCTION}()"
    )


async def scratch_count(table: str = SCRATCH_TABLE) -> int:
    return await admin_scalar(f"SELECT count(*) FROM {table}")


async def scratch_names(table: str = SCRATCH_TABLE) -> list[str]:
    return [row[0] for row in await admin_query(f"SELECT name FROM {table} ORDER BY id")]


@asynccontextmanager
async def temporary_role(prefix: str) -> AsyncGenerator[str]:
    name = f"{prefix}_{RUN_ID}"
    await admin_query(f"DROP ROLE IF EXISTS {name}")
    await admin_query(f"CREATE ROLE {name}")
    try:
        yield name
    finally:
        await admin_query(f"DROP ROLE IF EXISTS {name}")


@asynccontextmanager
async def temporary_login_role(prefix: str, password: str) -> AsyncGenerator[str]:
    name = f"{prefix}_{RUN_ID}"
    await admin_query(f"DROP ROLE IF EXISTS {name}")
    await admin_query(f"CREATE ROLE {name} LOGIN PASSWORD '{password}'")
    try:
        yield name
    finally:
        await admin_query(f"DROP ROLE IF EXISTS {name}")


async def set_role_password(name: str, password: str) -> None:
    await admin_query(f"ALTER ROLE {name} PASSWORD '{password}'")


async def set_role_login(name: str, *, login: bool) -> None:
    await admin_query(f"ALTER ROLE {name} {'LOGIN' if login else 'NOLOGIN'}")


async def server_version_tuple() -> tuple[int, int]:
    number = int(await admin_scalar("SHOW server_version_num"))
    major, minor = divmod(number, 10000)
    return major, minor


# --------------------------------------------------------------------------- backends and pools
async def backend_exists(pid: int) -> bool:
    return bool(await admin_scalar("SELECT count(*) FROM pg_stat_activity WHERE pid = %s", (pid,)))


async def backend_ends(pid: int, *, within: float = 5.0) -> bool:
    """True once the backend is gone, False when it is still there after `within` seconds."""

    async def gone() -> bool:
        return not await backend_exists(pid)

    try:
        async with admin_session():
            await wait_until(gone, within=within)
    except TimeoutError:
        return False
    return True


async def terminate_backend(pid: int) -> bool:
    await admin_query("SELECT pg_terminate_backend(%s)", (pid,))
    return await backend_ends(pid)


async def settled_stats(driver: Any, *, min_idle: int = 0, within: float = 5.0) -> PoolStats:
    """Pool counters once nothing is in use or waiting and `min_idle` connections are idle.

    Returns the current counters when that does not happen within `within` seconds.
    """

    async def idle() -> bool:
        stats = driver.pool_stats()
        return stats.in_use == 0 and stats.waiting == 0 and stats.idle >= min_idle

    with suppress(TimeoutError):
        await wait_until(idle, within=within)
    return driver.pool_stats()


@dataclass(frozen=True)
class Timed[T]:
    value: T | None
    error: BaseException | None
    elapsed: float


async def timed(coro: Any, *, limit: float = 8.0) -> Timed[Any]:
    """Await `coro` with a safety limit; capture its value or exception and the elapsed time."""
    started = time.monotonic()
    try:
        async with asyncio.timeout(limit):
            value = await coro
    except Exception as exc:
        return Timed(None, exc, time.monotonic() - started)
    return Timed(value, None, time.monotonic() - started)

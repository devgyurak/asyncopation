"""Helpers for the real PostgreSQL engine: its wrapper, `application_name` session counts, server
checks. The spies and settings overrides every backend uses are in `tests.support.lifecycle.live`."""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any

from tests.support.lifecycle.fakes import PG_ENGINE
from tests.support.lifecycle.live import patched_alias_settings


def forget_wrapper(alias: str) -> None:
    from asyncopation.compile import postgresql

    postgresql._WRAPPERS.pop(alias, None)


def injected_wrapper(alias: str) -> Any:
    from asyncopation.compile import postgresql

    return postgresql._WRAPPERS.get(alias)


def pg_engine() -> Any:
    from asyncopation.connection.engines import FACTORIES

    return FACTORIES[PG_ENGINE]()


@dataclass
class FailedThenRecovered:
    error: BaseException | None
    server_info_after_failure: Any
    entries_after_failure: list[tuple[str, Any]]
    entries_after_recovery: list[tuple[str, Any]]
    server_info_after_recovery: Any


async def fail_first_open_then_recover(alias: str = "default") -> FailedThenRecovered:
    """Open with a wrong password (fails), then reconfigure with the right one and open again."""
    from asyncopation.connection import configure, registry
    from asyncopation.connection.lifecycle import ensure_driver

    error: BaseException | None = None
    with patched_alias_settings(alias, PASSWORD="definitely-wrong"):
        configure()
        try:
            await ensure_driver(alias)
        except Exception as exc:
            error = exc
    after = (registry.server_info(alias), registry.entries())
    configure()
    await ensure_driver(alias)
    return FailedThenRecovered(
        error, after[0], after[1], registry.entries(), registry.server_info(alias)
    )


def compile_attempts_with_injected_wrapper(alias: str) -> int:
    """Sync connection attempts while compiling a query with the wrapper `setup()` injected."""
    from asyncopation.compile.scope import compile_scope
    from harness.catalog.models import Book
    from tests.support.connect_counter import count_sync_connection_attempts

    wrapper = injected_wrapper(alias)
    with (
        count_sync_connection_attempts() as counter,
        compile_scope(alias, wrapper, autocommit=True),
    ):
        Book.objects.filter(title="book-1").query.sql_with_params()
        wrapper.pg_version  # noqa: B018 - Django reads it for version-dependent SQL
    return counter.count


async def attempts_reading_pg_version_without_injection(alias: str) -> int:
    """Positive control for the tripwire: a compile wrapper that was never injected tries to
    connect when its server version is read."""
    from django.db import connections

    from asyncopation.compile.postgresql import PostgreSQLCompileWrapper
    from tests.support.connect_counter import count_sync_connection_attempts

    wrapper = PostgreSQLCompileWrapper(dict(connections.settings[alias]), alias)
    with count_sync_connection_attempts() as counter, contextlib.suppress(BaseException):
        wrapper.pg_version  # noqa: B018 - the read is the attempt
    return counter.count


def new_application_name() -> str:
    return f"asyncopation-test-{uuid.uuid4().hex[:12]}"


@contextlib.contextmanager
def application_name_override(name: str, alias: str = "default") -> Generator[None]:
    """Run with `OPTIONS["application_name"] = name` for `alias` (so its sessions can be counted)."""
    from django.db import connections

    options = {**connections.settings[alias].get("OPTIONS", {}), "application_name": name}
    with patched_alias_settings(alias, OPTIONS=options):
        yield


async def server_connections(name: str) -> int:
    """Sessions on the server whose `application_name` is `name` (pg_stat_activity)."""
    from tests.support.drivers.admin import admin_scalar

    return int(
        await admin_scalar(
            "SELECT count(*) FROM pg_stat_activity WHERE application_name = %s", [name]
        )
    )


async def _none_left(name: str) -> bool:
    return await server_connections(name) == 0


async def server_connections_after_settling(name: str) -> int:
    """`server_connections`, once the server has reaped the closed sessions (polled, bounded).

    Returns the count left at the bound instead of raising: behind a transaction-pooling proxy
    the server sessions outlive the client with its `application_name` (issue #89), and the
    scenarios that report this count also report other outcomes.
    """
    from harness.settings import PROXY
    from tests.support.aio import wait_until

    # behind a transaction pooler the count never settles to 0: do not wait the full bound there
    within = 1.0 if PROXY == "pgbouncer-transaction" else 10.0
    with contextlib.suppress(TimeoutError):
        await wait_until(lambda: _none_left(name), within=within)
    return await server_connections(name)


async def current_database_of_driver(alias: str = "default") -> str:
    """`SELECT current_database()` on a connection borrowed from the registry's driver."""
    from asyncopation.connection.lifecycle import ensure_driver

    driver = await ensure_driver(alias)
    async with driver.connection() as connection:
        rows = await connection.fetch_all("SELECT current_database()", None)
    return rows[0][0]

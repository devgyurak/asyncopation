"""Per-ENGINE wiring: driver factory, server-info probe and compile-wrapper injection (ADR-0004).

``connection`` stays engine-agnostic: everything that needs psycopg (the driver, and Django's
PostgreSQL backend behind ``compile.postgresql``) is imported inside the factory of its engine, so
a MySQL-only install never imports psycopg and ``import asyncopation`` imports none of it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from asyncopation.compile.server_info import ServerInfo
from asyncopation.drivers.base import AsyncDriver


@dataclass(frozen=True, slots=True)
class Engine:
    """What the lifecycle needs from one database engine."""

    prepare: Callable[..., Callable[[], AsyncDriver]]
    """``prepare(alias, settings_dict, *, use_tz, time_zone)``: resolve the configuration now (no
    I/O, but it may read the tz database, so never inside the loop) and return a zero-argument
    driver factory, called once per ``(alias, loop)`` when that entry opens."""

    probe: Callable[[AsyncDriver], ServerInfo]
    """Pure and synchronous: derive the alias-level server info from an *open* driver (ADR-0004
    Decision 2); it runs no query. PostgreSQL reads ``capabilities``; MySQL/MariaDB and Oracle read the
    ``server_data`` the driver's ``open()`` fetched (``SupportsServerData``)."""

    inject: Callable[[str, dict[str, Any], ServerInfo], Any]
    """``inject(alias, settings_dict, info)``: hand the info to the compile-only wrapper and return
    that wrapper (the registered one is reused while ``settings_dict``, ``info`` and
    ``(USE_TZ, TIME_ZONE)`` are unchanged, so calling it again is how the engine layer fetches the
    wrapper to compile with). The time zone is split in two: a change of those settings rebuilds the
    *wrapper* (its derived ``timezone`` / ``timezone_name``), but a driver session that is already
    open keeps the time zone ``prepare`` resolved at ``configure()`` (ADR-0008 Decision 5)."""


def _postgresql() -> Engine:
    from asyncopation._django.apps import is_installed
    from asyncopation.compile.postgresql import wrapper_for
    from asyncopation.compile.server_info import PostgreSQLServerInfo
    from asyncopation.drivers.postgresql import PostgresDriver
    from asyncopation.drivers.postgresql.settings import build_config

    def prepare(
        alias: str, settings_dict: dict[str, Any], *, use_tz: bool, time_zone: str
    ) -> Callable[[], AsyncDriver]:
        # Like Django, hstore/citext handlers exist only with django.contrib.postgres installed;
        # resolved now (ADR-0003 Decision 2), so a later INSTALLED_APPS change needs configure().
        config = build_config(
            alias,
            settings_dict,
            use_tz=use_tz,
            time_zone=time_zone,
            register_contrib_types=is_installed("django.contrib.postgres"),
        )
        return lambda: PostgresDriver(config)

    def probe(driver: AsyncDriver) -> ServerInfo:
        major, minor = driver.capabilities.server_version[:2]
        return PostgreSQLServerInfo(pg_version=major * 10000 + minor)

    def inject(alias: str, settings_dict: dict[str, Any], info: ServerInfo) -> Any:
        if not isinstance(info, PostgreSQLServerInfo):
            raise TypeError(f"expected PostgreSQLServerInfo, got {type(info).__name__}")
        return wrapper_for(alias, settings_dict, info)

    return Engine(prepare, probe, inject)


def _mysql() -> Engine:
    # MySQL and MariaDB share the ENGINE; Django tells them apart by the server's VERSION().
    from asyncopation.compile.mysql import wrapper_for
    from asyncopation.compile.server_info import MySQLServerInfo
    from asyncopation.drivers.mysql import MySQLDriver
    from asyncopation.drivers.mysql.server_data import MySQLServerData
    from asyncopation.drivers.mysql.settings import build_config

    def prepare(
        alias: str, settings_dict: dict[str, Any], *, use_tz: bool, time_zone: str
    ) -> Callable[[], AsyncDriver]:
        config = build_config(alias, settings_dict, use_tz=use_tz, time_zone=time_zone)
        return lambda: MySQLDriver(config)

    def probe(driver: AsyncDriver) -> ServerInfo:
        # The driver's open() ran Django's `mysql_server_data` SELECT once (ADR-0003 Decision 2);
        # this stays pure and synchronous like PostgreSQL's.
        data = getattr(driver, "server_data", None)
        if not isinstance(data, MySQLServerData):
            raise TypeError(
                "expected a driver exposing MySQLServerData (SupportsServerData), "
                f"got {type(driver).__name__}"
            )
        return MySQLServerInfo(
            version=data.version,
            sql_mode=data.sql_mode,
            default_storage_engine=data.default_storage_engine,
            sql_auto_is_null=data.sql_auto_is_null,
            lower_case_table_names=data.lower_case_table_names,
            has_zoneinfo_database=data.has_zoneinfo_database,
        )

    def inject(alias: str, settings_dict: dict[str, Any], info: ServerInfo) -> Any:
        if not isinstance(info, MySQLServerInfo):
            raise TypeError(f"expected MySQLServerInfo, got {type(info).__name__}")
        return wrapper_for(alias, settings_dict, info)

    return Engine(prepare, probe, inject)


def _oracle() -> Engine:
    from asyncopation.compile.oracle import wrapper_for
    from asyncopation.compile.server_info import OracleServerInfo
    from asyncopation.drivers.oracle import OracleDriver
    from asyncopation.drivers.oracle.driver import OracleServerData
    from asyncopation.drivers.oracle.settings import build_config

    def prepare(
        alias: str, settings_dict: dict[str, Any], *, use_tz: bool, time_zone: str
    ) -> Callable[[], AsyncDriver]:
        config = build_config(
            alias, settings_dict, use_tz=use_tz
        )  # the session is in UTC, or as the server
        return lambda: OracleDriver(config)

    def probe(driver: AsyncDriver) -> ServerInfo:
        data = getattr(driver, "server_data", None)
        if not isinstance(data, OracleServerData):
            raise TypeError(
                f"expected a driver exposing OracleServerData (SupportsServerData), got {type(driver).__name__}"
            )
        return OracleServerInfo(version=data.version, uses_likec=data.uses_likec)

    def inject(alias: str, settings_dict: dict[str, Any], info: ServerInfo) -> Any:
        if not isinstance(info, OracleServerInfo):
            raise TypeError(f"expected OracleServerInfo, got {type(info).__name__}")
        return wrapper_for(alias, settings_dict, info)

    return Engine(prepare, probe, inject)


FACTORIES: dict[str, Callable[[], Engine]] = {
    "django.db.backends.postgresql": _postgresql,
    "django.db.backends.mysql": _mysql,
    "django.db.backends.oracle": _oracle,
}
"""Django ``ENGINE`` string -> lazy engine factory (MySQL and MariaDB share one). PostGIS needs a
PostGIS compile wrapper first, so its ENGINE is unsupported until then."""

_GIS_PREFIX = "django.contrib.gis.db.backends."


def resolve_engine(alias: str, engine: str, asyncopation: Any) -> str:
    """The canonical engine name for an alias (ADR-0027 Decision 11).

    ``ASYNCOPATION["engine"]`` names the one of Django's three engines that a project backend in
    ``ENGINE`` is a subclass of. Without the key ``ENGINE`` is returned unchanged. The project
    backend is never imported or inspected; the value is trusted, and a GIS engine stays refused.
    """
    if asyncopation is None:
        return engine
    if not isinstance(asyncopation, Mapping):
        raise ImproperlyConfigured(
            f"DATABASES[{alias!r}]['ASYNCOPATION'] must be a mapping, not "
            f"{type(asyncopation).__name__}."
        )
    if "engine" not in asyncopation:
        return engine
    if engine.startswith(_GIS_PREFIX):
        raise ImproperlyConfigured(
            f"asyncopation: ENGINE {engine!r} of {alias!r} is not supported, even with "
            "ASYNCOPATION['engine']: the engines of django.contrib.gis need a compile wrapper of "
            "their own."
        )
    declared = asyncopation["engine"]
    if not isinstance(declared, str) or declared not in FACTORIES:
        raise ImproperlyConfigured(
            f"asyncopation: DATABASES[{alias!r}]['ASYNCOPATION']['engine'] must be one of "
            f"{', '.join(sorted(FACTORIES))}; got {type(declared).__name__}."
        )
    if engine in FACTORIES and declared != engine:
        raise ImproperlyConfigured(
            f"asyncopation: DATABASES[{alias!r}]['ASYNCOPATION']['engine'] is {declared!r}, but "
            f"ENGINE is {engine!r}."
        )
    return declared

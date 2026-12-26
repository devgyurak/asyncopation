"""Translate a Django ``DATABASES`` entry into python-oracledb connection and pool settings. No I/O."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import oracledb
from django.core.exceptions import ImproperlyConfigured

from asyncopation._django.oracle_params import SESSION_SQL, SESSION_SQL_UTC, dsn
from asyncopation.drivers.pool_options import pool_options

# As the `oracle` extra; each minor version is taken by hand (ADR-0024 Decision 1).
_SUPPORTED = "26.2."
_CONNECT_PARAMETERS = frozenset(inspect.signature(oracledb.connect_async).parameters)
# Keys that would replace what the driver sets, take a connection from a pool of python-oracledb, or run synchronous code
# of the project in the event loop. `params` can hold all of them, and `extra_auth_params` calls plugins for a token.
_DRIVER_OWNED_OPTIONS = frozenset(
    {
        "dsn", "user", "password", "params", "pool_alias", "conn_class",
        "extra_auth_params", "on_connect_callback", "operation_callback", "round_trip_callback",
    }
)  # fmt: skip


@dataclass(frozen=True)
class OracleConfig:
    """Everything an ``OracleDriver`` needs, resolved without I/O."""

    alias: str
    conn_kwargs: dict[str, Any] = field(repr=False)  # has the password
    """``oracledb.connect_async`` arguments."""
    session_sql: tuple[str, ...]
    min_size: int
    max_size: int
    acquire_timeout: float
    max_waiting: int
    max_idle: float
    health_checks: bool


def check_library() -> None:
    """Raises ``ImproperlyConfigured`` for a python-oracledb, or a mode of it, that the driver does not support. While the
    configuration is read it concerns this alias only; ``setup()`` opens the others."""
    if not oracledb.is_thin_mode():
        raise ImproperlyConfigured(
            "asyncopation needs python-oracledb's Thin mode, and this process is in Thick mode"
            " (oracledb.init_oracle_client() was called): its asyncio connections work in Thin mode only."
        )
    if not oracledb.__version__.startswith(_SUPPORTED):
        raise ImproperlyConfigured(
            f"asyncopation supports python-oracledb {_SUPPORTED}x, and {oracledb.__version__} is installed: what a"
            " cancel leaves behind differs between versions. Install django-asyncopation[oracle]."
        )


# Ported from django/db/backends/oracle/base.py::DatabaseWrapper.get_connection_params, DatabaseWrapper.get_new_connection @ 6.1.4
# Ported from django/db/backends/base/base.py::BaseDatabaseWrapper.check_settings @ 6.1.4
# Changes: OPTIONS is checked against `connect_async()`; `use_returning_into = False` is refused; `OPTIONS["pool"]` is
# Django's own and is left out: ours is in `ASYNCOPATION`.
def build_config(alias: str, settings_dict: dict[str, Any], *, use_tz: bool) -> OracleConfig:
    """Resolve a ``DATABASES`` entry; raises ``ImproperlyConfigured``."""
    check_library()
    if settings_dict.get("TIME_ZONE") is not None and not use_tz:
        raise ImproperlyConfigured(
            f"Connection '{alias}' cannot set TIME_ZONE because USE_TZ is False."
        )
    options = dict(settings_dict.get("OPTIONS") or {})
    options.pop("pool", None)
    if not options.pop("use_returning_into", True):
        raise ImproperlyConfigured(
            f"DATABASES[{alias!r}]['OPTIONS']['use_returning_into'] = False is not supported by asyncopation:"
            " it would need further queries after each insert."
        )
    unknown = sorted(str(key) for key in options if key not in _CONNECT_PARAMETERS)
    owned = sorted(str(key) for key in options if key in _DRIVER_OWNED_OPTIONS)
    if callable(options.get("access_token")):  # python-oracledb would call it in the event loop
        owned.append("access_token (a function)")
    if unknown or owned:
        raise ImproperlyConfigured(
            f"DATABASES[{alias!r}]['OPTIONS'] cannot be used with asyncopation: keys python-oracledb does not accept"
            f" {unknown}; keys the driver sets itself or does not support {owned}"
        )
    pool = pool_options(
        alias, _asyncopation_options(alias, settings_dict.get("ASYNCOPATION")).get("pool")
    )
    return OracleConfig(
        alias=alias,
        conn_kwargs={
            "user": settings_dict["USER"],
            "password": settings_dict["PASSWORD"],
            "dsn": dsn(settings_dict),
            **options,
        },
        session_sql=SESSION_SQL_UTC if use_tz else SESSION_SQL,
        min_size=pool["min_size"],
        max_size=pool["max_size"],
        acquire_timeout=float(pool["timeout"]),
        max_waiting=pool["max_waiting"],
        max_idle=float(pool["max_idle"]),
        health_checks=bool(settings_dict.get("CONN_HEALTH_CHECKS")),
    )


def _asyncopation_options(alias: str, option: Any) -> Mapping[str, Any]:
    if option is None:
        return {}
    if not isinstance(option, Mapping) or set(option) - {"pool"}:
        raise ImproperlyConfigured(
            f"DATABASES[{alias!r}]['ASYNCOPATION'] must be a mapping with the key 'pool' (optional)."
        )
    return option

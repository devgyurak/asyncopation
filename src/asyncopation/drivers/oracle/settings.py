"""Translate a Django ``DATABASES`` entry into python-oracledb connection and pool settings. No I/O."""

from __future__ import annotations

import inspect
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import oracledb
from django.core.exceptions import ImproperlyConfigured

from asyncopation._django.oracle_params import SESSION_SQL, SESSION_SQL_UTC, dsn
from asyncopation.drivers.passwords import check_password_function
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
    password_function: Any = field(default=None, repr=False)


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
    asyncopation = _asyncopation_options(alias, settings_dict.get("ASYNCOPATION"))
    password_function = asyncopation.get("password")
    if password_function is not None:
        options.pop("password", None)
    unknown = sorted(str(key) for key in options if key not in _CONNECT_PARAMETERS)
    owned = sorted(str(key) for key in options if key in _DRIVER_OWNED_OPTIONS)
    if callable(options.get("access_token")):  # python-oracledb would call it in the event loop
        owned.append("access_token (a function)")
    if unknown or owned:
        raise ImproperlyConfigured(
            f"DATABASES[{alias!r}]['OPTIONS'] cannot be used with asyncopation: keys python-oracledb does not accept"
            f" {unknown}; keys the driver sets itself or does not support {owned}"
        )
    if password_function is not None and "access_token" in options:
        raise ImproperlyConfigured(
            f"DATABASES[{alias!r}]['OPTIONS']['access_token'] cannot be used beside "
            "ASYNCOPATION['password']."
        )
    pool = pool_options(alias, asyncopation.get("pool"))
    dsn_value = dsn(settings_dict)
    if password_function is not None:
        _check_connection_strings(
            alias, settings_dict.get("USER"), settings_dict.get("NAME"), dsn_value
        )
    conn_kwargs = {
        "user": settings_dict["USER"],
        "dsn": dsn_value,
        **options,
    }
    if password_function is None:
        conn_kwargs["password"] = settings_dict["PASSWORD"]
    return OracleConfig(
        alias=alias,
        conn_kwargs=conn_kwargs,
        session_sql=SESSION_SQL_UTC if use_tz else SESSION_SQL,
        min_size=pool["min_size"],
        max_size=pool["max_size"],
        acquire_timeout=float(pool["timeout"]),
        max_waiting=pool["max_waiting"],
        max_idle=float(pool["max_idle"]),
        health_checks=bool(settings_dict.get("CONN_HEALTH_CHECKS")),
        password_function=password_function,
    )


def _credentials_error(alias: str) -> ImproperlyConfigured:
    return ImproperlyConfigured(
        f"DATABASES[{alias!r}]['NAME'] must not contain credentials when "
        "ASYNCOPATION['password'] is set: put the user in USER and the address in NAME "
        "(with USER set, host:1521/service or //host/service are addresses)."
    )


def _check_connect_string(alias: str, value: str) -> None:
    """Refuse credentials in an address, and a URL that python-oracledb would give to a protocol hook:
    one may read a file or ask a server in the event loop, and find credentials there
    (``config-file://``, ``ldap://``). No URL is parsed here, because that calls the hooks."""
    text = value.strip()
    if not text:
        return
    if text.startswith("("):
        params = oracledb.ConnectParams()
        try:
            params.parse_connect_string(text)
        except oracledb.Error:
            raise ImproperlyConfigured(
                f"DATABASES[{alias!r}]['NAME'] is not a valid Oracle connect descriptor."
            ) from None
        return
    url = re.match(r"([a-z][a-z0-9+.-]*:)?//", text, re.IGNORECASE)
    address = text if url is None else text.partition("?")[0]  # only a URL has a query
    if "@" in address:
        raise _credentials_error(alias)
    if url is not None and (url[1] or "tcp:").lower() not in ("tcp:", "tcps:"):
        raise ImproperlyConfigured(
            f"DATABASES[{alias!r}]['NAME'] must be an address when ASYNCOPATION['password'] is set: "
            "a URL with tcp://, tcps:// or a leading //, host:1521/service or a connect descriptor."
        )


def _check_connection_strings(alias: str, user: Any, name: Any, dsn_value: Any) -> None:
    if not user:  # python-oracledb would read `user/password` in the address
        raise ImproperlyConfigured(
            f"DATABASES[{alias!r}]['USER'] must be set, and ['NAME'] must not contain credentials, "
            "when ASYNCOPATION['password'] is set: put the user in USER and the address in NAME "
            "(with USER set, host:1521/service or //host/service are addresses)."
        )
    checked: list[Any] = []
    for value in (name, dsn_value):
        if not isinstance(value, str) or any(value is seen for seen in checked):
            continue
        checked.append(value)
        _check_connect_string(alias, value)


def _asyncopation_options(alias: str, option: Any) -> Mapping[str, Any]:
    if option is None:
        return {}
    if not isinstance(option, Mapping) or set(option) - {"pool", "password", "engine"}:
        raise ImproperlyConfigured(
            f"DATABASES[{alias!r}]['ASYNCOPATION'] must be a mapping with the keys 'pool', "
            "'password' and 'engine' (all optional)."
        )
    if "password" in option:
        check_password_function(alias, option["password"])
    return option

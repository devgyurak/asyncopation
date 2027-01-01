"""Django settings shared by tests, the e2e site and the benchmark site.

The database is selected through environment variables:
    ASYNCOPATION_DB       postgresql (default) | mysql | mariadb | oracle (`make oracle-up`)
    ASYNCOPATION_ORACLE_SERVICE  default FREEPDB1 (Oracle 23); XEPDB1 is the service of Oracle XE, version 21
    ASYNCOPATION_TEST_DB_NAME  name of the test database (default test_asyncopation; a worker of pytest-xdist
                          adds its own name to it)
    ASYNCOPATION_DB_NAME  force the database name (e2e/bench server processes point at the test DB)
    ASYNCOPATION_DB_HOST  default 127.0.0.1
    ASYNCOPATION_DB_USER  default asyncopation (the e2e lifespan server on MySQL/MariaDB logs in
                          as a user of its own, so its sessions are countable in the processlist)
    ASYNCOPATION_CONN_MAX_AGE  Django CONN_MAX_AGE (default 0; the WSGI benchmark keeps connections)
    ASYNCOPATION_ASGI_HANDLER  `django` serves the site with Django's ASGI handler (default: ours, ADR-0018)
    ASYNCOPATION_DB_POOL  the pool's max_size (default: no Django pool, Asyncopation's default size). On
                          PostgreSQL and Oracle Django pools too; its MySQL backend has no pool
    ASYNCOPATION_DB_PROXY  unset: connect to the database directly (default) | pgbouncer-session |
                           pgbouncer-transaction (PostgreSQL) | proxysql (MySQL and MariaDB);
                           `make proxy-up` / `make proxysql-up`, issue #89
"""

from __future__ import annotations

import os
from typing import Any

VENDOR = os.environ.get("ASYNCOPATION_DB", "postgresql")
HOST = os.environ.get("ASYNCOPATION_DB_HOST", "127.0.0.1")

_BACKENDS: dict[str, dict[str, Any]] = {
    "postgresql": {"ENGINE": "django.db.backends.postgresql", "PORT": 25432},
    "mysql": {"ENGINE": "django.db.backends.mysql", "PORT": 23306},
    "mariadb": {"ENGINE": "django.db.backends.mysql", "PORT": 23307},
    "oracle": {"ENGINE": "django.db.backends.oracle", "PORT": 21530},
}

if VENDOR not in _BACKENDS:
    raise RuntimeError(f"ASYNCOPATION_DB must be one of {sorted(_BACKENDS)}, got {VENDOR!r}")

# The database server's own port. Tests that observe the server (pg_stat_activity, the processlist,
# catalog set-up) connect here even when the alias goes through a proxy.
DIRECT_PORT: int = _BACKENDS[VENDOR]["PORT"]

# Connection proxies in front of the database services (docker-compose `proxy` profile), per
# server they stand in front of. Each entry changes the port and turns on only what the pooling
# mode needs: transaction pooling cannot keep a server-side cursor open across transactions, so
# Django's documented DISABLE_SERVER_SIDE_CURSORS is set there (docs/proxy-measurements.md has the
# measurements).
_PROXIES: dict[str, dict[str, dict[str, Any]]] = {
    "pgbouncer-session": {"postgresql": {"PORT": 25433}},
    "pgbouncer-transaction": {"postgresql": {"PORT": 25434, "DISABLE_SERVER_SIDE_CURSORS": True}},
    "proxysql": {"mysql": {"PORT": 23316}, "mariadb": {"PORT": 23317}},
}
PROXY: str | None = os.environ.get("ASYNCOPATION_DB_PROXY") or None
if PROXY is not None and PROXY not in _PROXIES:
    raise RuntimeError(
        f"ASYNCOPATION_DB_PROXY must be one of {sorted(_PROXIES)} or unset, got {PROXY!r}"
    )
if PROXY is not None and VENDOR not in _PROXIES[PROXY]:
    raise RuntimeError(
        f"ASYNCOPATION_DB_PROXY={PROXY} needs ASYNCOPATION_DB={' or '.join(_PROXIES[PROXY])}"
    )

_ORACLE_SERVICE = os.environ.get("ASYNCOPATION_ORACLE_SERVICE", "FREEPDB1")
# The two servers we test with, told apart by their service: settings cannot ask one. The self-check of the harness does.
ORACLE_VERSION = 21 if _ORACLE_SERVICE == "XEPDB1" else 23
# Oracle stores the value of a generated column from 23.7 on; before, it computes it in every query (`Invoice.total`).
STORES_GENERATED_COLUMNS = VENDOR != "oracle" or ORACLE_VERSION >= 23

_db: dict[str, Any] = {
    **_BACKENDS[VENDOR],
    "HOST": HOST,
    "NAME": os.environ.get("ASYNCOPATION_DB_NAME", "asyncopation"),
    "USER": os.environ.get("ASYNCOPATION_DB_USER", "asyncopation"),
    "PASSWORD": "asyncopation",
    "CONN_MAX_AGE": int(os.environ.get("ASYNCOPATION_CONN_MAX_AGE", "0")),
    "TEST": {"NAME": os.environ.get("ASYNCOPATION_TEST_DB_NAME") or "test_asyncopation"},
}
if PROXY is not None:
    _db.update(_PROXIES[PROXY][VENDOR])
if VENDOR == "oracle":
    # A service name goes into NAME, with the address: with HOST and PORT Django takes NAME for a SID.
    _db.update(
        NAME=f"{HOST}:{DIRECT_PORT}/{_ORACLE_SERVICE}",
        HOST="",
        PORT="",
        # The tables of the tests go into the schema of the ordinary user: creating a user and a tablespace for them, as
        # Django does by default, needs an administrator. `migrate` skips what a run before has created.
        TEST={
            "CREATE_DB": False,
            "CREATE_USER": False,
            "USER": _db["USER"],
            "PASSWORD": _db["PASSWORD"],
        },
    )
if VENDOR in ("mysql", "mariadb"):
    _db["OPTIONS"] = {"charset": "utf8mb4"}
    _db["TEST"] = {
        **_db["TEST"],
        "CHARSET": "utf8mb4",
        "COLLATION": "utf8mb4_0900_ai_ci" if VENDOR == "mysql" else None,
    }

_pool = os.environ.get("ASYNCOPATION_DB_POOL")
if _pool:
    _sizes = {"min_size": 1, "max_size": int(_pool)}
    if VENDOR == "postgresql":
        _db["OPTIONS"] = {**_db.get("OPTIONS", {}), "pool": _sizes}
    else:
        _db["ASYNCOPATION"] = {"pool": _sizes}
    if VENDOR == "oracle":  # each of the two has its own key there
        _db["OPTIONS"] = {"pool": {"min": 1, "max": int(_pool)}}

DATABASES = {"default": _db}

SECRET_KEY = "asyncopation-test-only"
DEBUG = False
ALLOWED_HOSTS = ["*"]
USE_TZ = True
TIME_ZONE = "UTC"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

INSTALLED_APPS = [
    "asyncopation",
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.sessions",
    "harness.catalog",
]
if VENDOR == "postgresql":
    # contrib.postgres fields (hstore, citext) exist on PostgreSQL only; keeping them in their own
    # app keeps the MySQL/MariaDB migrations free of extension operations (#43).
    INSTALLED_APPS += ["django.contrib.postgres", "harness.pgcatalog"]
MIDDLEWARE: list[str] = []
ROOT_URLCONF = "harness.site.urls"
ASGI_APPLICATION = "harness.site.asgi.application"
WSGI_APPLICATION = "harness.site.wsgi.application"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": os.environ.get("ASYNCOPATION_LOG_LEVEL", "WARNING")},
}

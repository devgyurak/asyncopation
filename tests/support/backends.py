"""Backend gates expressed as markers (never as control flow in test modules)."""

from __future__ import annotations

import pytest
from django.core.exceptions import ImproperlyConfigured

from harness.settings import DATABASES, PROXY, VENDOR

POSTGRESQL_ONLY = pytest.mark.skipif(
    VENDOR != "postgresql", reason="the asyncmy driver arrives with issue #7"
)

# Before #7 nothing opens a connection or compiles on MySQL/MariaDB, so these would pass trivially
# there (and strict xfail cannot be used: they do not fail).
TRIVIAL_BEFORE_ASYNCMY = pytest.mark.skipif(
    VENDOR != "postgresql",
    reason="before asyncmy (#7) nothing opens or compiles on MySQL/MariaDB: the assertion is vacuous",
)
POSTGRESQL_SQL_ONLY = pytest.mark.skipif(
    VENDOR != "postgresql", reason="PostgreSQL-only SQL (django.contrib.postgres full-text search)"
)
PGCATALOG_ONLY = pytest.mark.skipif(
    VENDOR != "postgresql",
    reason="harness.pgcatalog (hstore, citext) is installed on PostgreSQL only",
)

MYSQL_FAMILY_ONLY = pytest.mark.skipif(VENDOR == "postgresql", reason="MySQL/MariaDB-specific SQL")
MYSQL_ONLY = pytest.mark.skipif(VENDOR != "mysql", reason="MySQL-specific SQL")
MARIADB_ONLY = pytest.mark.skipif(VENDOR != "mariadb", reason="MariaDB-specific SQL")
# MySQL cannot select from the table it updates (`update_can_self_select`): Django runs the
# sub-select of an UPDATE through a join while compiling, which needs a connection.
SELF_SELECT_UPDATE_ONLY = pytest.mark.skipif(
    VENDOR == "mysql", reason="MySQL runs a pre-select query while compiling a joined UPDATE"
)

# MySQL/MariaDB execution lands with #7; strict so the marker is removed when it does.
# Until then the registry has no engine for those backends, so the first open raises
# `ImproperlyConfigured` ("not supported yet"); tests that capture errors into a differential
# outcome see that as a mismatch, an `AssertionError`. Anything else (a driver import error, a
# TypeError in the wrapper) is a real failure and is not xfailed.
# Only for tests that open a driver: a test whose error is raised before any driver opens (an
# unconfigured alias, an argument error of `aget` / `afirst`) passes on MySQL/MariaDB, would XPASS
# under this strict marker and so lives in a module without it (`test_read_api_before_io.py`).
# The suites have been run on MySQL and MariaDB (with `mysqlclient` built locally for the sync
# side), where these tests xfail.
XFAIL_UNTIL_ASYNCMY = pytest.mark.xfail(
    VENDOR != "postgresql",
    raises=(AssertionError, ImproperlyConfigured),
    strict=True,
    reason="MySQL/MariaDB async execution arrives with issue #7 (asyncmy driver)",
)


# --------------------------------------------------------------------------- connection proxies
# Issue #89: `make test-proxy` runs a subset of the suite with ASYNCOPATION_DB_PROXY set
# (PgBouncer in session or transaction mode) plus the measurements in tests/integration/proxy/.
# The exclusions below name what a proxy changes; docs/proxy-measurements.md lists the tests.
PROXY_ONLY = pytest.mark.skipif(
    PROXY is None, reason="measures a connection proxy: set ASYNCOPATION_DB_PROXY (make test-proxy)"
)
PGBOUNCER_SESSION_ONLY = pytest.mark.skipif(
    PROXY != "pgbouncer-session", reason="measured behaviour of PgBouncer session pooling"
)
PGBOUNCER_TRANSACTION_ONLY = pytest.mark.skipif(
    PROXY != "pgbouncer-transaction", reason="measured behaviour of PgBouncer transaction pooling"
)
NEEDS_SERVER_SIDE_CURSORS = pytest.mark.skipif(
    bool(DATABASES["default"].get("DISABLE_SERVER_SIDE_CURSORS")),
    reason="the alias sets DISABLE_SERVER_SIDE_CURSORS (the pgbouncer-transaction harness): "
    "streams use client cursors, there is no server cursor or FETCH to observe",
)
CLIENT_OWNS_BACKEND = pytest.mark.skipif(
    PROXY is not None,
    reason="behind a pooler, discarding a client connection ends its server backend only when "
    "that backend is left inside a transaction (open or failed); otherwise PgBouncer resets it "
    "and hands it to the next client (an idle autocommit client; a COMMIT the cancel ended; "
    "after begin() alone, where psycopg has not sent BEGIN yet)",
)
CLIENT_BOUND_TO_BACKEND = pytest.mark.skipif(
    PROXY == "pgbouncer-transaction",
    reason="transaction pooling: a client's statements outside a transaction may run on any "
    "server backend - equal pids across them hold only through PgBouncer's LIFO reuse - and "
    "server sessions keep the last client's application_name after it closed, so backend pids "
    "and sessions counted per application_name do not describe a client",
)
BACKEND_TERMINATION_DIRECT_ONLY = pytest.mark.skipif(
    PROXY is not None,
    reason="terminating a client's backend behind PgBouncer: session mode reports the next "
    "transaction as psycopg InternalError (not a disconnect), transaction mode does not reach "
    "the client at all (tests/integration/proxy/test_pgbouncer_cancel.py)",
)

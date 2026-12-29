"""Backend gates expressed as markers (never as control flow in test modules)."""

from __future__ import annotations

import pytest

from harness.settings import DATABASES, ORACLE_VERSION, PROXY, VENDOR

POSTGRESQL_ONLY = pytest.mark.skipif(
    VENDOR != "postgresql",
    reason="PostgreSQL-only SQL or error class (DISTINCT ON, set-returning annotations)",
)

# psycopg cancels a statement on the server; asyncmy only closes the socket, so MySQL/MariaDB run a
# cancelled statement on (ADR-0003 Decision 7, amended 2026-11-30). python-oracledb asks the server to stop, but
# `DBMS_SESSION.SLEEP` of the slow statements goes on, so the driver gives the connection up (ADR-0024 Decision 7).
SERVER_SIDE_CANCEL_ONLY = pytest.mark.skipif(
    VENDOR != "postgresql", reason="only psycopg stops every statement on the server, a sleep too"
)
NO_SERVER_SIDE_CANCEL_ONLY = pytest.mark.skipif(
    VENDOR == "postgresql",
    reason="asyncmy closes the socket and sends no KILL QUERY; Oracle does not interrupt a sleep",
)
POSTGRESQL_SQL_ONLY = pytest.mark.skipif(
    VENDOR != "postgresql", reason="PostgreSQL-only SQL (django.contrib.postgres full-text search)"
)
PGCATALOG_ONLY = pytest.mark.skipif(
    VENDOR != "postgresql",
    reason="harness.pgcatalog (hstore, citext) is installed on PostgreSQL only",
)

# Django's collector sets a nullable CASCADE foreign key to NULL before deleting the rows when the
# backend cannot defer constraint checks (`features.can_defer_constraint_checks`: PostgreSQL and Oracle can).
DEFERRED_CONSTRAINT_CHECKS_ONLY = pytest.mark.skipif(
    VENDOR in ("mysql", "mariadb"), reason="MySQL and MariaDB check a constraint at once"
)
NO_DEFERRED_CONSTRAINT_CHECKS_ONLY = pytest.mark.skipif(
    VENDOR not in ("mysql", "mariadb"),
    reason="PostgreSQL and Oracle defer constraint checks (no NULL update first)",
)

MYSQL_FAMILY_ONLY = pytest.mark.skipif(
    VENDOR not in ("mysql", "mariadb"), reason="MySQL/MariaDB-specific SQL"
)
PLAIN_VALUES_ONLY = pytest.mark.skipif(
    VENDOR == "postgresql", reason="psycopg takes aware datetimes and memoryviews as they are"
)
# Django refuses them on Oracle before anything is sent (tests/integration/oracle/test_reads_live.py).
SLICED_LOCKS_ONLY = pytest.mark.skipif(
    VENDOR == "oracle", reason="Django refuses select_for_update() with a slice, and so exists()"
)
JSON_CONTAINS_ONLY = pytest.mark.skipif(
    VENDOR == "oracle", reason="Django refuses contains and contained_by of a JSONField"
)
ORACLE_ONLY = pytest.mark.skipif(VENDOR != "oracle", reason="what only Oracle does")
NOT_ON_ORACLE = pytest.mark.skipif(VENDOR == "oracle", reason="Oracle does it in its own way")
RELEASES_SAVEPOINTS_ONLY = pytest.mark.skipif(
    VENDOR == "oracle", reason="Oracle has no RELEASE SAVEPOINT, and Django refuses none there"
)
_OLD_ORACLE = VENDOR == "oracle" and ORACLE_VERSION < 23
ORACLE_BEFORE_23_ONLY = pytest.mark.skipif(not _OLD_ORACLE, reason="what Oracle did before 23")
NOT_ON_ORACLE_BEFORE_23 = pytest.mark.skipif(
    _OLD_ORACLE, reason="Django cannot read it (tests/integration/oracle/test_reads_live.py)"
)
ORACLE_FROM_23_ONLY = pytest.mark.skipif(
    VENDOR != "oracle" or _OLD_ORACLE, reason="what Oracle does from 23 on"
)
EXPLAIN_ONLY = pytest.mark.skipif(VENDOR == "oracle", reason="Django has no explain() on Oracle")
EMPTY_SELECT_LIST_REFUSED = pytest.mark.skipif(
    VENDOR == "postgresql", reason="PostgreSQL takes a SELECT without a column"
)
EMPTY_STRING_IS_A_VALUE = pytest.mark.skipif(
    VENDOR == "oracle",
    reason="an empty string is NULL (tests/integration/oracle/test_reads_live.py)",
)
MYSQL_ONLY = pytest.mark.skipif(VENDOR != "mysql", reason="MySQL-specific SQL")
MARIADB_ONLY = pytest.mark.skipif(VENDOR != "mariadb", reason="MariaDB-specific SQL")
DELETE_RETURNING_ONLY = pytest.mark.skipif(
    VENDOR in ("mysql", "oracle"),
    reason="MySQL has no DELETE ... RETURNING, and on Oracle the rows go into variables that raw() cannot give",
)
# MySQL cannot select from the table it updates (`update_can_self_select`): Django runs the
# sub-select of an UPDATE through a join while compiling, which needs a connection.
SELF_SELECT_UPDATE_ONLY = pytest.mark.skipif(
    VENDOR == "mysql", reason="MySQL runs a pre-select query while compiling a joined UPDATE"
)
# How a transaction with a stream still open ends (ADR-0003 Decision 5, ADR-0001 Decision 7): the
# asyncmy driver drains an unbuffered stream and drops the connection at a ROLLBACK
# (`rollback_discards_open_streams`), psycopg closes a server-side cursor at once, and closing one of Oracle sends nothing.
DRAINS_STREAMS_ONLY = pytest.mark.skipif(
    VENDOR not in ("mysql", "mariadb"),
    reason="the asyncmy driver drains unbuffered streams and drops them at a ROLLBACK",
)
CLOSES_CURSORS_ONLY = pytest.mark.skipif(
    VENDOR in ("mysql", "mariadb"),
    reason="a stream is closed without reading its rest: psycopg sends a CLOSE, python-oracledb nothing",
)


# --------------------------------------------------------------------------- connection proxies
# Issue #89: `make test-proxy` (PgBouncer in session or transaction mode) and `make test-proxysql` run
# a subset of the suite with ASYNCOPATION_DB_PROXY set plus the measurements in tests/integration/proxy/.
# The exclusions below name what a proxy changes; docs/proxy-measurements.md lists the tests.
_PGBOUNCER = PROXY is not None and PROXY.startswith("pgbouncer-")
PGBOUNCER_ONLY = pytest.mark.skipif(
    not _PGBOUNCER, reason="measures PgBouncer: set ASYNCOPATION_DB_PROXY (make test-proxy)"
)
PROXYSQL_ONLY = pytest.mark.skipif(
    PROXY != "proxysql", reason="measures ProxySQL: set ASYNCOPATION_DB_PROXY (make test-proxysql)"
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
    reason="behind a pooler a client connection does not own its server backend (ProxySQL: neither "
    "in autocommit nor after a transaction); behind PgBouncer discarding one "
    "ends the backend only when it is left inside a transaction (open or failed); otherwise "
    "session mode resets it (DISCARD ALL) and transaction mode, which runs no reset query, has "
    "released it already, and PgBouncer hands it to the next client (an idle autocommit client; "
    "a COMMIT the cancel ended; after begin() alone, where psycopg has not sent BEGIN yet) - so "
    "neither an ended backend nor an equal pid in the next borrow tells whether the driver "
    "discarded or kept the client connection (the same_client facets do)",
)
CLIENT_BOUND_TO_BACKEND = pytest.mark.skipif(
    PROXY in ("pgbouncer-transaction", "proxysql"),
    reason="transaction pooling (ProxySQL's multiplexing too): a client's statements outside a "
    "transaction may run on any server backend - equal pids across them hold only through PgBouncer's LIFO reuse - and "
    "server sessions keep the last client's application_name after it closed, so backend pids "
    "and sessions counted per application_name do not describe a client",
)
CANCELLED_STATEMENT_RUNS_ON = pytest.mark.skipif(
    PROXY == "proxysql",
    reason="ProxySQL stops the statement of a client that disconnected; without it MySQL / MariaDB "
    "finish the statement (tests/integration/proxy/proxysql/test_proxysql_cancel.py)",
)
BACKEND_TERMINATION_DIRECT_ONLY = pytest.mark.skipif(
    PROXY is not None,
    reason="terminating an idle client's backend behind PgBouncer: session mode reports the next "
    "transaction as Django's InternalError (not a disconnect), transaction mode does not reach "
    "the client (a backend lost inside a transaction does: tests/integration/proxy/"
    "test_pgbouncer_cancel.py); ProxySQL runs the next statement on another thread",
)

NOT_POSTGRESQL_ONLY = pytest.mark.skipif(
    VENDOR == "postgresql", reason="the PostgreSQL driver reports these errors differently"
)

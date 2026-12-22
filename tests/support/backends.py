"""Backend gates expressed as markers (never as control flow in test modules)."""

from __future__ import annotations

import pytest

from harness.settings import VENDOR

POSTGRESQL_ONLY = pytest.mark.skipif(
    VENDOR != "postgresql",
    reason="PostgreSQL-only SQL or error class (DISTINCT ON, set-returning annotations)",
)

# psycopg cancels a statement on the server; asyncmy only closes the socket, so MySQL/MariaDB run a
# cancelled statement on (ADR-0003 Decision 7, amended 2026-11-30).
SERVER_SIDE_CANCEL_ONLY = pytest.mark.skipif(
    VENDOR != "postgresql", reason="only psycopg cancels a statement on the server"
)
NO_SERVER_SIDE_CANCEL_ONLY = pytest.mark.skipif(
    VENDOR == "postgresql", reason="asyncmy closes the socket and sends no KILL QUERY"
)
POSTGRESQL_SQL_ONLY = pytest.mark.skipif(
    VENDOR != "postgresql", reason="PostgreSQL-only SQL (django.contrib.postgres full-text search)"
)
PGCATALOG_ONLY = pytest.mark.skipif(
    VENDOR != "postgresql",
    reason="harness.pgcatalog (hstore, citext) is installed on PostgreSQL only",
)

# Django's collector sets a nullable CASCADE foreign key to NULL before deleting the rows when the
# backend cannot defer constraint checks (`features.can_defer_constraint_checks`: PostgreSQL only).
DEFERRED_CONSTRAINT_CHECKS_ONLY = pytest.mark.skipif(
    VENDOR != "postgresql", reason="deferred constraint checks are PostgreSQL-only"
)
NO_DEFERRED_CONSTRAINT_CHECKS_ONLY = pytest.mark.skipif(
    VENDOR == "postgresql", reason="PostgreSQL defers constraint checks (no NULL update first)"
)

MYSQL_FAMILY_ONLY = pytest.mark.skipif(VENDOR == "postgresql", reason="MySQL/MariaDB-specific SQL")
MYSQL_ONLY = pytest.mark.skipif(VENDOR != "mysql", reason="MySQL-specific SQL")
MARIADB_ONLY = pytest.mark.skipif(VENDOR != "mariadb", reason="MariaDB-specific SQL")
# MySQL cannot select from the table it updates (`update_can_self_select`): Django runs the
# sub-select of an UPDATE through a join while compiling, which needs a connection.
SELF_SELECT_UPDATE_ONLY = pytest.mark.skipif(
    VENDOR == "mysql", reason="MySQL runs a pre-select query while compiling a joined UPDATE"
)
# How a transaction with a stream still open ends (ADR-0003 Decision 5, ADR-0001 Decision 7): the
# asyncmy driver drains an unbuffered stream and drops the connection at a ROLLBACK
# (`rollback_discards_open_streams`), psycopg closes a server-side cursor at once.
DRAINS_STREAMS_ONLY = pytest.mark.skipif(
    VENDOR == "postgresql",
    reason="the asyncmy driver drains unbuffered streams and drops them at a ROLLBACK",
)
CLOSES_CURSORS_ONLY = pytest.mark.skipif(
    VENDOR != "postgresql", reason="psycopg closes a server-side cursor at once (CLOSE)"
)

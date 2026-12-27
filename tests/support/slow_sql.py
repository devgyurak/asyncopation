"""Slow statements for cancellation and concurrency tests, and a probe that finds them on the server.

Each slow statement carries a token in its text, so a probe counts only that statement (other
worktrees and earlier tests may sleep on the same server). MySQL / MariaDB evaluate `SLEEP()` once
per scanned row, so a slow read filters one pk: it sleeps once on every backend, and a cancelled
one (asyncmy sends no `KILL`, ADR-0003 Decision 7) does not keep a session busy row after row.
"""

from __future__ import annotations

import uuid

from django.db import connection

from harness.settings import PROXY, VENDOR
from tests.support.oracle_sleep import SLEEP_FUNCTION
from tests.support.seeded import in_sync

SLEEP_SECONDS = 3  # long enough that three statements started together overlap with a wide margin
_SLEEP_SQL = {
    "postgresql": f"(SELECT pg_sleep({SLEEP_SECONDS})) IS NOT NULL",
    # MySQL 8.4 drops an uncorrelated `(SELECT SLEEP(n)) IS NOT NULL` without running it, so the
    # call sits directly in the predicate (once per scanned row).
    "mysql": f"SLEEP({SLEEP_SECONDS}) = 0",
    "mariadb": f"SLEEP({SLEEP_SECONDS}) = 0",
    # Oracle sleeps in a procedure only: `oracle_sleep.create_sleep()` makes this function of it.
    "oracle": f"{SLEEP_FUNCTION}({SLEEP_SECONDS}) = 0",
}


def new_token() -> str:
    """A token for the text of one slow statement."""
    return f"asyncopation-slow-{uuid.uuid4().hex}"


def sleep_sql(token: str) -> str:
    """A WHERE clause that sleeps `SLEEP_SECONDS` per scanned row and carries `token`."""
    return f"{_SLEEP_SQL[VENDOR]} AND '{token}' IS NOT NULL"


# Statements other sessions are running whose text contains a marker (the probe's own is excluded).
_RUNNING_SQL = {
    "postgresql": (
        "SELECT COUNT(*) FROM pg_stat_activity"
        " WHERE state = 'active' AND query LIKE %s AND pid <> pg_backend_pid()"
    ),
    "mysql": (
        "SELECT COUNT(*) FROM performance_schema.processlist"
        " WHERE info LIKE %s AND id <> CONNECTION_ID()"
    ),
    "mariadb": (
        "SELECT COUNT(*) FROM information_schema.processlist"
        " WHERE info LIKE %s AND id <> CONNECTION_ID()"
    ),
}


async def statements_running(token: str) -> int:
    """How many statements carrying `token` other sessions are running on the server now.

    Behind a connection proxy (issue #89) the server is observed over a direct connection, never
    through the proxy under test. On Oracle an ordinary user does not see the sessions."""
    if VENDOR == "oracle":
        from tests.support.oracle_admin import oracle_statements_running

        return await oracle_statements_running(token)
    if PROXY is not None:
        from tests.support.live_backend import admin_scalar

        return int(await admin_scalar(_RUNNING_SQL[VENDOR], [f"%'{token}'%"]))

    def count() -> int:
        with connection.cursor() as cursor:
            cursor.execute(_RUNNING_SQL[VENDOR], [f"%'{token}'%"])
            (running,) = cursor.fetchone() or (0,)
            return int(running)

    return await in_sync(count)

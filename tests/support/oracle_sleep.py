"""A function that sleeps, for Oracle: it has a procedure for that only, which no `SELECT` can call."""

from __future__ import annotations

from django.db import connection

SLEEP_FUNCTION = "asyncopation_sleep"


def create_sleep() -> None:
    """Create the function in the schema of the tests (Django removes the `/`, and would remove the last `;` without it)."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"CREATE OR REPLACE FUNCTION {SLEEP_FUNCTION}(seconds IN NUMBER) RETURN NUMBER IS "
            "BEGIN DBMS_SESSION.SLEEP(seconds); RETURN 0; END;/"
        )

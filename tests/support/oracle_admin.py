"""Oracle's own view of its sessions, through connections of the administrator (an ordinary user may not see them)."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import oracledb
from django.db import connections


def admin_login() -> dict[str, str]:
    """The administrator of the container: it has the same password as the user of the tests."""
    return {"user": "system", "password": connections.settings["default"]["PASSWORD"]}


@asynccontextmanager
async def admin_connection() -> AsyncGenerator[Any]:
    connection = await oracledb.connect_async(
        **admin_login(), dsn=connections.settings["default"]["NAME"]
    )
    try:
        yield connection
    finally:
        await connection.close()


async def oracle_statements_running(token: str) -> int:
    """How many statements whose text contains `token` as a literal other sessions run now."""
    async with admin_connection() as connection:
        ((running,),) = await connection.fetchall(
            "SELECT COUNT(*) FROM v$session s JOIN v$sql q ON q.sql_id = s.sql_id AND q.child_number = s.sql_child_number"
            " WHERE s.status = 'ACTIVE' AND s.sid <> SYS_CONTEXT('USERENV', 'SID') AND q.sql_fulltext LIKE :1",
            [f"%'{token}'%"],
        )
    return int(running)


async def end_oracle_session(sid: int) -> bool:
    """Disconnect the session `sid` of the tests at once; whether there was one."""
    async with admin_connection() as connection:
        found = await connection.fetchall("SELECT serial# FROM v$session WHERE sid = :1", [sid])
        for (serial,) in found:
            await connection.execute(f"ALTER SYSTEM DISCONNECT SESSION '{sid},{serial}' IMMEDIATE")
    return bool(found)

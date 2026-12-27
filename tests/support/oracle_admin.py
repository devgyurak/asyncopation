"""Oracle's own view of its sessions, through connections of the administrator (an ordinary user may not see them)."""

from __future__ import annotations

import threading
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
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


@contextmanager
def informed_listener() -> Generator[None]:
    """Tell the listener the number of sessions five times a second, in a thread.

    The tests open many connections in a short time. The listener counts them, and hears only once a minute how many have
    ended: it then refuses new ones (ORA-12516) although the server has room. Only the root container can tell it."""
    address, service = connections.settings["default"]["NAME"].rsplit("/", 1)
    root: Any = None
    told, done = threading.Event(), threading.Event()
    failed: list[Exception] = []  # what the attempts since the last one that worked raised

    def tell() -> None:
        nonlocal root
        while not done.wait(0.2):
            try:
                root = root or oracledb.connect(
                    **admin_login(), dsn=f"{address}/{service.removesuffix('PDB1')}"
                )
                with root.cursor() as cursor:
                    cursor.execute("ALTER SYSTEM REGISTER")
            except Exception as exc:
                failed.append(exc)
                root = None  # the next attempt has a new connection
            else:
                failed.clear()
                told.set()

    def check(works: bool) -> None:
        if not works:
            raise RuntimeError("the listener is not told the number of sessions") from next(
                iter(failed), None
            )

    thread = threading.Thread(target=tell, name="informed-listener", daemon=True)
    thread.start()
    try:
        check(told.wait(timeout=30))
        yield
    finally:
        done.set()
        thread.join(timeout=10)
        if root is not None and not thread.is_alive():
            root.close()
    check(len(failed) < 5 and not thread.is_alive())  # one second without an answer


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

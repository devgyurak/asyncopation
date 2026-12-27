"""Oracle's own view of its sessions, through connections of the administrator (an ordinary user may not see them)."""

from __future__ import annotations

import threading
from collections.abc import AsyncGenerator, Generator, Sequence
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import Any
from unittest import mock

import oracledb
from django.db import connections

from tests.support.aio import wait_until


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


SESSION_OF_ORACLE = "TO_NUMBER(SYS_CONTEXT('USERENV', 'SESSIONID'))"
"""The number of the session that asks. The server gives it to no other one, unlike the SID (`v$session.audsid`)."""

# The connection of the polling loop that runs in this task (`admin_session`), if any.
_POLLING_ADMIN: ContextVar[Any | None] = ContextVar("oracle_polling_admin", default=None)


@asynccontextmanager
async def admin_session() -> AsyncGenerator[None]:
    """Every query of this task as the administrator runs on one connection while active."""
    async with admin_connection() as connection:
        token = _POLLING_ADMIN.set(connection)
        try:
            yield
        finally:
            _POLLING_ADMIN.reset(token)


async def admin_scalar(sql: str, params: Sequence[Any] | None = None) -> Any:
    """The first column of the first row. The placeholders are `%s`, as in Django."""
    names = [f":{number}" for number, _ in enumerate(params or (), start=1)]
    statement = sql % tuple(names) if names else sql
    polling = _POLLING_ADMIN.get()
    if polling is not None:
        return (await polling.fetchone(statement, list(params or ())))[0]
    async with admin_connection() as connection:
        return (await connection.fetchone(statement, list(params or ())))[0]


async def oracle_statements_running(token: str) -> int:
    """How many statements whose text contains `token` as a literal other sessions run now."""
    return int(
        await admin_scalar(
            "SELECT COUNT(*) FROM v$session s JOIN v$sql q ON q.sql_id = s.sql_id AND q.child_number = s.sql_child_number"
            " WHERE s.status = 'ACTIVE' AND s.sid <> SYS_CONTEXT('USERENV', 'SID') AND q.sql_fulltext LIKE %s",
            [f"%'{token}'%"],
        )
    )


async def text_on_the_server(token: str) -> str:
    """The text of the short statement with the literal `token`, as the server received it."""
    return await admin_scalar("SELECT sql_text FROM v$sql WHERE sql_text LIKE %s", [f"%'{token}'%"])


async def waiting_for_a_row_of(session: int) -> int:
    """How many sessions wait for a row that the open transaction of `session` (`SESSION_OF_ORACLE`) changed."""
    return int(
        await admin_scalar(
            "SELECT COUNT(*) FROM v$session w JOIN v$session b ON b.sid = w.blocking_session"
            " WHERE w.event = 'enq: TX - row lock contention' AND w.state = 'WAITING' AND b.audsid = %s",
            [session],
        )
    )


async def end_oracle_session(session: int) -> bool:
    """Disconnect a session of the tests (`SESSION_OF_ORACLE`) at once; whether there was one and it is gone."""
    async with admin_connection() as connection:
        found = await connection.fetchall(
            "SELECT sid, serial# FROM v$session WHERE audsid = :1", [session]
        )
        for sid, serial in found:
            try:
                await connection.execute(
                    f"ALTER SYSTEM DISCONNECT SESSION '{sid},{serial}' IMMEDIATE"
                )
            except oracledb.DatabaseError as exc:
                if exc.args[0].code not in (30, 31):  # it ended meanwhile, or is about to
                    raise
    return bool(found) and await oracle_session_ends(session, within=10.0)


async def oracle_session_ends(session: int, *, within: float) -> bool:
    """True once the session is gone, False when the server still has it after `within` s."""

    async def gone() -> bool:
        return not await admin_scalar("SELECT COUNT(*) FROM v$session WHERE audsid = %s", [session])

    async with admin_session():
        try:
            await wait_until(gone, within=within)
        except TimeoutError:
            return False
    return True


@contextmanager
def tracked_oracle_sessions() -> Generator[list[tuple[int, int]]]:
    """SID and serial number of every connection the Oracle driver opens while active."""
    from asyncopation.drivers.oracle.driver import OracleDriver

    real = OracleDriver._connect
    seen: list[tuple[int, int]] = []

    async def recording(driver: OracleDriver) -> Any:
        session = await real(driver)
        seen.append((session.raw.session_id, session.raw.serial_num))
        return session

    with mock.patch.object(OracleDriver, "_connect", recording):
        yield seen


async def live_oracle_sessions(sessions: Sequence[tuple[int, int]]) -> int:
    """How many of `sessions` the server still has."""
    listed = ", ".join(f"({int(sid)}, {int(serial)})" for sid, serial in sessions)
    return int(
        await admin_scalar(f"SELECT COUNT(*) FROM v$session WHERE (sid, serial#) IN ({listed})")
    )

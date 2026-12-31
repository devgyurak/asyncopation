"""``AsyncDbConnection.discard()`` (ADR-0003) without a database: PostgreSQL against a server that never answers,
the other drivers against their fakes."""

from __future__ import annotations

import asyncio
import struct
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import psycopg
from psycopg_pool import AsyncConnectionPool

from asyncopation.drivers.postgresql.driver import _Borrow
from asyncopation.testing import RecordingDriver
from tests.support.aio import wait_until
from tests.support.executors.ops import raised_by
from tests.support.mysql_kill import FakeSession, kill_env
from tests.support.oracle_fakes import opened


def _message(kind: bytes, body: bytes = b"") -> bytes:
    return kind + struct.pack("!I", len(body) + 4) + body


_PARAMETERS = {"server_version": "17.0", "client_encoding": "UTF8"}
_HELLO = b"".join(
    (
        _message(b"R", struct.pack("!I", 0)),
        *(_message(b"S", f"{k}\0{v}\0".encode()) for k, v in _PARAMETERS.items()),
        _message(b"K", struct.pack("!II", 1, 1)),
        _message(b"Z", b"I"),
    )
)


@asynccontextmanager
async def silent_postgres() -> AsyncGenerator[tuple[AsyncConnectionPool, list[bytes]]]:
    """A pool of one connection to a server that lets everybody in and answers nothing, and what that server got."""
    got: list[bytes] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            size = struct.unpack("!I", await reader.readexactly(4))[0]
            await reader.readexactly(size - 4)
            writer.write(_HELLO)
            while data := await reader.read(4096):
                got.append(data)
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    pool = AsyncConnectionPool(
        f"host=127.0.0.1 port={port} user=u dbname=d sslmode=disable gssencmode=disable",
        min_size=1,
        max_size=1,
        open=False,
        kwargs={"autocommit": True, "cursor_factory": psycopg.AsyncClientCursor},
    )
    try:
        await pool.open(wait=True, timeout=5)
        yield pool, got
    finally:
        await pool.close()
        server.close()


def _borrow(pool: AsyncConnectionPool) -> _Borrow:
    config: Any = SimpleNamespace(server_side_binding=False, server_side_cursors=True)
    return _Borrow(pool, config)


@dataclass(frozen=True)
class DiscardedOnPostgres:
    error: BaseException | None
    has_ended: bool
    """The statement, soon after the connection was discarded."""
    same_number: bool
    """The connection that replaces it got the number of its socket, which is what makes this hard."""
    sent_after: list[bytes]


async def postgres_statement_under_way() -> DiscardedOnPostgres:
    """The connection goes back to the pool at once, which opens another one."""
    async with silent_postgres() as (pool, got):
        async with _borrow(pool) as connection:
            number = connection._raw.pgconn.socket
            slow = asyncio.create_task(raised_by(connection.fetch_all("SELECT 1", None)))
            await wait_until(lambda: asyncio.sleep(0, bool(got)))
            before = len(got)
            await connection.discard()
        async with _borrow(pool) as other:
            same = other._raw.pgconn.socket == number
            done, _ = await asyncio.wait({slow}, timeout=1)
        slow.cancel()
        return DiscardedOnPostgres(await slow, bool(done), same, got[before:])


# -- the same for every driver --------------------------------------------------------------------------
async def _twice(borrow: Any) -> None:
    async with borrow as connection:
        await connection.discard()
        await connection.discard()


async def _returned(borrow: Any) -> Any:
    async with borrow as connection:
        return connection


async def postgresql() -> tuple[bool, bool]:
    async with silent_postgres() as (pool, _):
        first = _borrow(pool)
        await _twice(first)
        returned = await _returned(_borrow(pool))
        async with _borrow(pool) as other:
            await returned.discard()
            return first._raw.closed, not other._raw.closed


async def mysql() -> tuple[bool, bool]:
    first, second = FakeSession(7), FakeSession(8)
    async with kill_env(FakeSession(99)) as env:
        env.serve(first)
        await _twice(env.driver.connection())
        env.serve(second, second)
        returned = await _returned(env.driver.connection())
        async with env.driver.connection():
            await returned.discard()
            return not first.connected, second.connected


async def oracle() -> tuple[bool, bool]:
    async with opened(max_size=1) as (driver, world):
        await _twice(driver.connection())
        first = world.connections[-1]
        returned = await _returned(driver.connection())
        async with driver.connection():
            await returned.discard()
            return first.terminated, not world.connections[-1].terminated


async def recorder() -> tuple[bool, bool]:
    driver = RecordingDriver()
    await driver.open()
    await _twice(driver.connection())
    after_two = driver.discarded
    returned = await _returned(driver.connection())
    await returned.discard()
    return after_two == 1, driver.discarded == 1


TWICE_AND_LATE = {
    "postgresql": postgresql,
    "mysql": mysql,
    "oracle": oracle,
    "recorder": recorder,
}


async def kills_after_a_discard() -> list[str]:
    """With ``kill_on_cancel``."""
    async with kill_env(FakeSession(99)) as env:
        env.serve(FakeSession(7))
        async with env.driver.connection() as connection:
            await connection.discard()
        await env.settle()
        return env.sent


async def recorded_after_a_discard_in_a_transaction() -> list[str]:
    driver = RecordingDriver()
    await driver.open()
    async with driver.connection() as connection:
        await connection.begin()
        await connection.discard()
    return [statement.kind for statement in driver.statements]

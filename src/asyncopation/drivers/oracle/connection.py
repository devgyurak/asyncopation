"""A borrowed python-oracledb connection (``AsyncDbConnection``).

The connection is in autocommit mode while borrowed. A transaction is autocommit switched off, which sends nothing;
``commit()`` and ``rollback()`` switch it on again (ADR-0024 Decision 9). An error inside a transaction leaves it open, as on
MySQL. A cursor that is still open does not stop other statements.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any, NoReturn

from django.db import InterfaceError

from asyncopation._django.oracle_params import (
    ServerFeatures,
    quote_name,
    returned_rows,
)
from asyncopation.drivers.base import ExecResult, Params
from asyncopation.drivers.oracle.cursor import Cursor
from asyncopation.drivers.oracle.errors import (
    ended_the_transaction,
    is_disconnect,
    raise_translated,
)
from asyncopation.drivers.oracle.session import Session

type Row = tuple[Any, ...]

_RELEASED_MESSAGE = "the connection was returned to the pool and can no longer be used"


class OracleConnection:
    """One borrowed connection. Errors are translated only around calls of the driver."""

    __slots__ = ("_features", "_session")

    def __init__(self, session: Session, features: ServerFeatures) -> None:
        self._session: Session | None = session
        self._features = features

    # ------------------------------------------------------------------ statements
    async def fetch_all(self, sql: str, params: Params) -> list[Row]:
        cursor = self._cursor()
        with cursor:
            sql, bound = self._prepared(cursor.prepared, sql, params)
            return await self._run(_fetched(cursor.cursor, sql, bound))

    async def execute(self, sql: str, params: Params) -> ExecResult:
        cursor = self._cursor()
        with cursor:
            statement, bound = self._prepared(cursor.prepared, sql, params)
            rows = await self._run(_fetched(cursor.cursor, statement, bound))
            description = cursor.cursor.description
            if description:
                columns = tuple(column[0] for column in description)
                return ExecResult(rowcount=cursor.cursor.rowcount, rows=rows, columns=columns)
            return ExecResult(rowcount=cursor.cursor.rowcount, rows=returned_rows(params))

    async def execute_many(self, sql: str, batch: Sequence[Params]) -> ExecResult:
        """Array DML, in one call of ``executemany()``. An error leaves the rows before it in the open transaction; outside one they are
        rolled back when the connection goes back to the pool."""
        batch = list(batch)
        if not batch:
            return ExecResult(rowcount=0)
        cursor = self._cursor()
        with cursor:
            sql, bound = self._prepared(cursor.prepared_many, sql, batch)
            await self._run(cursor.cursor.executemany(sql, bound))
            return ExecResult(rowcount=cursor.cursor.rowcount)

    @asynccontextmanager
    async def stream(
        self, sql: str, params: Params, chunk: int
    ) -> AsyncGenerator[AsyncIterator[list[Row]]]:
        cursor = self._cursor()
        with cursor:  # closing sends nothing: the server is told with the next statement
            cursor.cursor.arraysize = chunk
            cursor.cursor.prefetchrows = (
                chunk + 1
            )  # tells the end of `chunk` rows without a further round trip
            sql, bound = self._prepared(cursor.prepared, sql, params)
            await self._run(cursor.cursor.execute(sql, bound))
            yield self._chunks(cursor.cursor, chunk)

    async def _chunks(self, cursor: Any, chunk: int) -> AsyncIterator[list[Row]]:
        while rows := await self._run(cursor.fetchmany(chunk)):
            yield rows

    # ------------------------------------------------------------------ transactions
    async def begin(self) -> None:
        session = self._own()
        self._set_autocommit(session, False)
        session.in_transaction = True

    async def commit(self) -> None:
        session = self._own()
        try:
            await session.run(session.raw.commit())
        except Exception as exc:
            if not ended_the_transaction(exc):
                session.terminate()  # its transaction may still be open, and the next statement would commit it
            self._ended(session)
            self._fail(exc)
        self._ended(session)

    async def rollback(self) -> None:
        session = self._own()
        if not session.connected:  # closed after a cancel or by the server: nothing to undo
            session.in_transaction = False
            return
        try:
            await session.run(session.raw.rollback())
        except Exception as exc:
            session.terminate()
            self._ended(session)
            self._fail(exc)
        self._ended(session)

    async def savepoint(self, sid: str) -> None:
        await self._command(f"SAVEPOINT {quote_name(sid)}")

    # Ported from django/db/backends/oracle/base.py::DatabaseWrapper._savepoint_commit @ 6.1.4
    # Changes: nothing is added to a query log, our observers are told by the executor; a connection
    # that is back in the pool is refused.
    async def release_savepoint(self, sid: str) -> None:
        """Oracle cannot release one. Django sends nothing either, and counts it."""
        self._own()

    async def rollback_to_savepoint(self, sid: str) -> None:
        await self._command(f"ROLLBACK TO SAVEPOINT {quote_name(sid)}")

    async def discard(self) -> None:
        if self._session is not None:
            self._session.terminate()

    # ------------------------------------------------------------------ plumbing
    async def _command(self, sql: str) -> None:
        cursor = self._cursor()
        with cursor:
            await self._run(cursor.cursor.execute(sql))

    def _own(self) -> Session:
        if self._session is None:
            raise InterfaceError(_RELEASED_MESSAGE)
        return self._session

    def _cursor(self) -> Cursor:
        try:
            return Cursor(self._own().raw, self._features)  # ty: ignore[too-many-positional-arguments]
        except Exception as exc:
            self._fail(exc)

    def _prepared(self, prepare: Callable[..., tuple[str, Any]], sql: str, params: Any) -> Any:
        """python-oracledb may refuse a value here, before anything is sent."""
        try:
            return prepare(sql, params)
        except Exception as exc:
            self._fail(exc)

    async def _run(self, call: Any) -> Any:
        if self._session is None:  # an iterator of a stream that is used too late
            call.close()
            raise InterfaceError(_RELEASED_MESSAGE)
        try:
            return await self._session.run(call)
        except Exception as exc:
            self._fail(exc)

    def _set_autocommit(self, session: Session, value: bool) -> None:
        try:
            session.raw.autocommit = value
        except Exception as exc:
            self._fail(exc)

    def _ended(self, session: Session) -> None:
        session.in_transaction = False
        if session.connected:
            self._set_autocommit(session, True)

    def _fail(self, exc: Exception) -> NoReturn:
        """Close a connection that is lost, and re-raise ``exc`` as its ``django.db`` class."""
        try:
            if self._session is not None and is_disconnect(exc):
                self._session.terminate()
            raise_translated(exc)
        finally:
            del exc  # no reference cycle through its traceback (see `raise_as`)

    def release(self) -> None:
        """The connection is back in the pool: any further use raises ``InterfaceError``."""
        self._session = None


async def _fetched(cursor: Any, sql: str, bound: Any) -> list[Row]:
    """Run a statement and read its rows, if it has any, as one call."""
    await cursor.execute(sql, bound)
    return await cursor.fetchall() if cursor.description else []

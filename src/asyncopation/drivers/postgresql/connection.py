"""A borrowed psycopg3 connection (``AsyncDbConnection``).

Mirrors Django's sync PostgreSQL backend (6.1): client-side binding by default
(``AsyncClientCursor``; streams use ``ClientCursorMixin`` + ``AsyncServerCursor`` like Django's
``ServerSideCursor``), psycopg's server-side binding with ``OPTIONS["server_side_binding"] =
True``. The choice lives in the cursor classes selected at pool creation and in
``_stream_cursor``; no other code branches on it.
"""

from __future__ import annotations

import asyncio
import itertools
import os
import socket
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from contextlib import asynccontextmanager, suppress
from typing import Any, NoReturn

import psycopg
from django.db import InterfaceError
from psycopg.client_cursor import ClientCursorMixin
from psycopg.pq import ExecStatus, TransactionStatus

from asyncopation.drivers.base import ExecResult, Params
from asyncopation.drivers.errors import raise_mapped
from asyncopation.drivers.postgresql.errors import is_disconnect

type Row = tuple[Any, ...]

_IDLE = TransactionStatus.IDLE
_INERROR = TransactionStatus.INERROR
_TUPLE_STATUSES = frozenset(
    {ExecStatus.TUPLES_OK, ExecStatus.SINGLE_TUPLE, ExecStatus.TUPLES_CHUNK}
)
_CURSOR_IDS = itertools.count(1)
_RECOVERY_TIMEOUT = 5.0  # seconds to cancel + roll back a statement before discarding
# Per-process part of stream cursor names: read from the OS (never from the seedable `random`
# module) and read again in a child after fork(), which inherits the parent's value.
_PROCESS_TOKEN = os.urandom(8).hex()


def _new_process_token() -> None:
    global _PROCESS_TOKEN  # one value per process, replaced only after fork()
    _PROCESS_TOKEN = os.urandom(8).hex()


if hasattr(os, "register_at_fork"):  # POSIX only; there is no fork() to follow elsewhere
    os.register_at_fork(after_in_child=_new_process_token)


def _stream_cursor_name() -> str:
    """A server cursor name other processes practically never use: the counter keeps names in one
    process apart (a pooled connection outlives the wrapper that borrowed it) and the process
    token, 64 random bits, makes a clash with another process's names improbable (not
    impossible). Behind a transaction-pooling proxy a held cursor's FETCH can land
    on a server connection holding another process's cursor; with a shared name it would read
    that cursor's rows, with distinct names it fails (issue #89, docs/proxy-measurements.md)."""
    return f"_asyncopation_curs_{_PROCESS_TOKEN}_{next(_CURSOR_IDS)}"


# Ported from django/db/backends/postgresql/base.py::ServerSideCursor @ 6.1.3
# Changes: ``Database.ServerCursor`` -> ``AsyncServerCursor``; Django's ``CursorMixin`` (callproc,
# which we do not expose) is dropped.
class AsyncClientServerCursor(ClientCursorMixin, psycopg.AsyncServerCursor):
    """A named cursor that binds parameters client side (what Django's streams use)."""


_RELEASED_MESSAGE = "the connection was returned to the pool and can no longer be used"


class _ReleasedConnection:
    """Stands in for the raw connection once it went back to the pool (ADR-0001 rule 5 spirit)."""

    __slots__ = ()

    def __getattr__(self, name: str) -> NoReturn:
        raise InterfaceError(_RELEASED_MESSAGE)


_RELEASED: Any = _ReleasedConnection()


class PostgresConnection:
    """One borrowed connection. Errors are translated only around driver I/O (never around the
    caller's code) and a hot-path statement costs one ``try``/``except``, no context managers."""

    __slots__ = ("_open_cursors", "_raw", "_server_side_binding", "_server_side_cursors")

    def __init__(
        self, raw: psycopg.AsyncConnection, *, server_side_binding: bool, server_side_cursors: bool
    ) -> None:
        self._raw = raw
        self._open_cursors: list[Any] = []  # stream cursors not closed yet (normally one)
        self._server_side_binding = server_side_binding
        self._server_side_cursors = server_side_cursors

    # ------------------------------------------------------------------ statements
    async def fetch_all(self, sql: str, params: Params) -> list[Row]:
        try:
            async with self._raw.cursor() as cursor:
                await _execute(cursor, sql, params)
                return await cursor.fetchall() if _has_result(cursor) else []
        except asyncio.CancelledError:
            await self._recover_from_cancel()
            raise
        except Exception as exc:
            await self._fail(exc)

    async def execute(self, sql: str, params: Params) -> ExecResult:
        try:
            async with self._raw.cursor() as cursor:
                await _execute(cursor, sql, params)
                if not _has_result(cursor):
                    return ExecResult(rowcount=cursor.rowcount)
                columns = tuple(column.name for column in cursor.description or ())
                rows = await cursor.fetchall()
                return ExecResult(rowcount=cursor.rowcount, rows=rows, columns=columns)
        except asyncio.CancelledError:
            await self._recover_from_cancel()
            raise
        except Exception as exc:
            await self._fail(exc)

    async def execute_many(self, sql: str, batch: Sequence[Params]) -> ExecResult:
        try:
            async with self._raw.cursor() as cursor:
                await cursor.executemany(sql, batch)  # ty: ignore[invalid-argument-type]
                return ExecResult(rowcount=cursor.rowcount)
        except asyncio.CancelledError:
            await self._recover_from_cancel()
            raise
        except Exception as exc:
            await self._fail(exc)

    @asynccontextmanager
    async def stream(
        self, sql: str, params: Params, chunk: int
    ) -> AsyncGenerator[AsyncIterator[list[Row]]]:
        cursor = None
        failed = False
        try:
            try:
                cursor = self._stream_cursor()
                self._open_cursors.append(cursor)
                await _execute(cursor, sql, params)
            except asyncio.CancelledError:
                await self._discard()  # state of the cursor/statement is unknown
                raise
            except Exception as exc:
                await self._fail(exc)
            try:
                yield self._chunks(cursor, chunk)  # the caller's body is not wrapped
            except asyncio.CancelledError:
                # A held (autocommit) cursor survives a rollback and the statement state is
                # unknown: never hand this connection back (ADR-0001 6b).
                await self._discard()
                raise
        except BaseException:
            failed = True  # an error from the statement or the body wins over a failing CLOSE
            raise
        finally:
            if cursor is not None:
                await self._close_cursor(cursor, quiet=failed)

    async def _chunks(self, cursor: Any, chunk: int) -> AsyncIterator[list[Row]]:
        while True:
            if self._raw is _RELEASED:  # a stale iterator must not touch the next borrower
                raise InterfaceError(_RELEASED_MESSAGE)
            try:
                rows = await cursor.fetchmany(chunk)
            except asyncio.CancelledError:
                await self._discard()  # a cancelled FETCH leaves the open cursor in unknown state
                raise
            except Exception as exc:
                await self._fail(exc)
            if not rows:
                return
            yield rows

    def _stream_cursor(self) -> Any:
        if not self._server_side_cursors:  # DISABLE_SERVER_SIDE_CURSORS: chunk a client cursor
            return self._raw.cursor()
        name = _stream_cursor_name()
        # Ported from django/db/backends/postgresql/base.py::create_cursor @ 6.1.3
        # Changes: none in the decision logic (`withhold=connection.autocommit`, scrollable=False);
        # the cursor must survive outside a transaction. Added: DISABLE_SERVER_SIDE_CURSORS falls
        # back to a client cursor (see above) instead of Django's per-queryset check. Not ported:
        # the `register_tzloader` call for a cursor whose connection adapters carry another time
        # zone - our connections always get the adapters template for their own zone.
        withhold = self._raw.autocommit
        if self._server_side_binding:
            return self._raw.cursor(name, scrollable=False, withhold=withhold)
        return AsyncClientServerCursor(self._raw, name=name, scrollable=False, withhold=withhold)

    async def _close_cursor(self, cursor: Any, *, quiet: bool = False) -> None:
        """CLOSE a stream cursor when its stream ends.

        A CLOSE that fails inside a transaction raises (as Django does), mapped to ``django.db``
        per ADR-0003 D4 (Django leaves it unmapped): e.g. the cursor vanished with a savepoint
        rollback. Inside a transaction a failed CLOSE marks the cursor closed and forgets it only
        when the error is ``InvalidCursorName`` or the cursor is not held; a held cursor otherwise
        stays tracked and ``reset()`` closes it after the rollback. ``quiet`` (an earlier error is
        already propagating) only means the CLOSE error is not raised; the cursor is handled by the
        same rule. In autocommit the error is swallowed and the cursor stays tracked: ``reset()``
        retries.
        """
        raw = self._raw
        if raw is _RELEASED:  # reset() already closed it; never touch the next borrower
            return
        status = raw.pgconn.transaction_status
        if status == _INERROR:
            # psycopg silently skips the CLOSE in a failed transaction and still marks the cursor
            # closed. A held (autocommit) cursor survives the rollback and needs the real CLOSE
            # later: keep it tracked, reset() closes it after the rollback. An ordinary cursor
            # dies with the transaction; marking it closed now is all that is left to do.
            if not getattr(cursor, "withhold", False):
                await cursor.close()
                self._forget(cursor)
            return
        idle_autocommit = raw.autocommit and status == _IDLE
        try:
            await cursor.close()
        except asyncio.CancelledError:
            await self._discard()  # CLOSE may not have run: a held cursor must not reach the pool
            raise
        except psycopg.Error as exc:
            if idle_autocommit:
                return  # stays tracked: reset() retries
            if isinstance(exc, psycopg.errors.InvalidCursorName) or not getattr(
                cursor, "withhold", False
            ):
                await _mark_closed(cursor)  # the server cursor is gone, or dies with the rollback
                self._forget(cursor)
            # else (e.g. QueryCanceled on a live held cursor): stays tracked, reset() closes it
            if not quiet:
                await self._fail(exc)
            return
        self._forget(cursor)

    def _forget(self, cursor: Any) -> None:
        with suppress(ValueError):
            self._open_cursors.remove(cursor)

    # ------------------------------------------------------------------ transactions
    async def begin(self) -> None:
        # Leave autocommit like Django's set_autocommit(False): psycopg issues BEGIN lazily with
        # the configured isolation level.
        try:
            await self._raw.set_autocommit(False)
        except asyncio.CancelledError:
            await self._recover_from_cancel()
            raise
        except Exception as exc:
            await self._fail(exc)

    async def commit(self) -> None:
        try:
            await self._raw.commit()
        except asyncio.CancelledError:
            # Not _leave_transaction: a cancelled COMMIT leaves the outcome unknown.
            await self._recover_from_cancel()
            raise
        except Exception as exc:
            with suppress(Exception):  # the original error is the one to report
                await self._leave_transaction()  # a failed COMMIT still ended the transaction
            await self._fail(exc)
        await self._leave_transaction()

    async def rollback(self) -> None:
        if self._raw.closed:  # discarded after a cancel or disconnect: the transaction is gone
            return
        try:
            await self._raw.rollback()
        except asyncio.CancelledError:
            await self._recover_from_cancel()
            raise
        except Exception as exc:
            with suppress(Exception):
                await self._leave_transaction()
            await self._fail(exc)
        await self._leave_transaction()

    async def savepoint(self, sid: str) -> None:
        await self.execute(f"SAVEPOINT {_quote(sid)}", None)

    async def release_savepoint(self, sid: str) -> None:
        await self.execute(f"RELEASE SAVEPOINT {_quote(sid)}", None)

    async def rollback_to_savepoint(self, sid: str) -> None:
        await self.execute(f"ROLLBACK TO SAVEPOINT {_quote(sid)}", None)

    async def discard(self) -> None:
        raw = self._raw
        if raw is _RELEASED or raw.closed:
            return
        try:
            # psycopg waits on the number of the socket, which the next connection gets once this one is closed. So the
            # statement has to end first: its socket is at an end now.
            _shut_down(raw.pgconn.socket)
            with suppress(TimeoutError):
                async with asyncio.timeout(_RECOVERY_TIMEOUT), raw.lock:
                    pass
        finally:
            await self._discard()

    # ------------------------------------------------------------------ plumbing
    async def _leave_transaction(self) -> None:
        """Back to autocommit once the server has ended the transaction.

        A COMMIT that fails (e.g. a deferred constraint) still ends the transaction: the server
        rolls back and is IDLE again, so the caller's next statement must autocommit as usual.
        """
        raw = self._raw
        if not raw.closed and not raw.autocommit and raw.pgconn.transaction_status == _IDLE:
            await raw.set_autocommit(True)

    async def _fail(self, exc: Exception) -> NoReturn:
        """Discard a dead connection, then re-raise ``exc`` as its ``django.db`` class."""
        try:
            if isinstance(exc, psycopg.Error) and (is_disconnect(exc) or self._raw.broken):
                await self._discard()
            raise_mapped(exc, psycopg)
        finally:
            del exc  # no reference cycle through its traceback (see `raise_as`)

    async def _recover_from_cancel(self) -> None:
        """Leave the connection idle or discard it - never hand back an unknown state.

        Worst case this waits ``_RECOVERY_TIMEOUT`` (5 s: cancel request + draining the aborted
        statement + ROLLBACK) before discarding; a second cancellation during recovery discards at
        once and propagates.
        """
        raw = self._raw
        try:
            if raw.closed:
                return
            if not raw.autocommit:
                # A cancelled statement inside a transaction: rolling back silently would let the
                # caller carry on in a new implicit transaction. The transaction is lost, so the
                # connection is too (ADR-0001 6c; the pinned executor marks the transaction broken).
                await self._discard()
            elif raw.pgconn.transaction_status != _IDLE:
                async with asyncio.timeout(_RECOVERY_TIMEOUT):
                    await raw.cancel_safe()
                    await raw.rollback()
                if raw.pgconn.transaction_status != _IDLE:
                    await self._discard()
        except Exception:
            await self._discard()
        except BaseException:
            await self._discard()
            raise

    async def reset(self) -> None:
        """Called when the connection goes back to the pool: end any open transaction and stream.

        psycopg's own exit path would COMMIT whatever is open, so a transaction started with a
        raw ``BEGIN`` (autocommit stays on) must be rolled back here, not only ``begin()`` ones. A
        stream still open (its cursor is ``WITH HOLD`` in autocommit) is CLOSEd; if that fails the
        connection is discarded.
        """
        raw = self._raw
        cursors, self._open_cursors = self._open_cursors, []
        if raw.closed:
            await _mark_all_closed(cursors)  # the session (and its cursors) is gone
            return
        if not cursors and raw.autocommit and raw.pgconn.transaction_status == _IDLE:
            return
        try:
            async with asyncio.timeout(_RECOVERY_TIMEOUT):
                if raw.pgconn.transaction_status != _IDLE:
                    await raw.rollback()  # drops ordinary server cursors, not held ones
                if not raw.autocommit:
                    await raw.set_autocommit(True)
                for cursor in cursors:
                    try:
                        await cursor.close()
                    except psycopg.errors.InvalidCursorName:
                        # A held cursor declared inside a raw BEGIN died with the rollback.
                        await _mark_closed(cursor)
        except Exception:
            # The body's outcome (including a CancelledError) must win over a failed cleanup.
            await self._discard()
            await _mark_all_closed(cursors)
        except BaseException:
            await self._discard()
            await _mark_all_closed(cursors)
            raise

    def release(self) -> None:
        """The connection is back in the pool: any further use raises ``InterfaceError``."""
        self._raw = _RELEASED

    async def _discard(self) -> None:
        # Errors while closing are irrelevant; a CancelledError must still propagate.
        with suppress(Exception):
            await self._raw.close()


def _shut_down(number: int) -> None:
    """End the connection of a socket that stays open, with nothing sent on it."""
    with suppress(OSError):
        end = socket.socket(fileno=number)
        try:
            end.shutdown(socket.SHUT_RDWR)
        finally:
            end.detach()


async def _execute(cursor: Any, sql: str, params: Params) -> None:
    # Like Django's CursorWrapper: `params is None` means "no parameters" (no `%` processing).
    if params is None:
        await cursor.execute(sql)
    else:
        await cursor.execute(sql, params)


def _quote(sid: str) -> str:
    # Ported from django/db/backends/postgresql/operations.py::quote_name @ 6.1.3 - unchanged.
    return sid if sid.startswith('"') and sid.endswith('"') else f'"{sid}"'


def _has_result(cursor: Any) -> bool:
    """``cursor.description is not None`` without building the ``Column`` list (hot path)."""
    result = cursor.pgresult
    # Same test as psycopg's `description`: columns, or a tuples result with zero columns
    # (`SELECT`), which Django's sync cursor returns as `[()]`.
    return result is not None and bool(result.nfields or result.status in _TUPLE_STATUSES)


async def _mark_closed(cursor: Any) -> None:
    """Mark a server cursor closed on the client only (psycopg's base-class ``close``)."""
    with suppress(Exception):
        await super(psycopg.AsyncServerCursor, cursor).close()


async def _mark_all_closed(cursors: list[Any]) -> None:
    for cursor in cursors:
        await _mark_closed(cursor)

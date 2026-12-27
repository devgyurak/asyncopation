"""A borrowed asyncmy connection (``AsyncDbConnection``).

The connection is in autocommit mode while borrowed. A transaction is ``BEGIN`` with autocommit
left on; when the server ends it by itself the session switches to ``SET autocommit = 0`` until
``commit()`` / ``rollback()`` / release switch it back (ADR-0003 Decision 5). A failed ``COMMIT``,
``ROLLBACK`` or autocommit restore discards the connection. asyncmy closes a connection whose
statement or fetch is cancelled, so every cancel path only has to notice that the connection is
gone (ADR-0003 Decision 7).

An unbuffered stream left early is drained. Inside a transaction the drain has no total bound
(the transaction needs the connection) unless the task is being cancelled; outside one, and while
cancelling, it is bounded by ``_RECOVERY_TIMEOUT``. ``rollback()`` with a stream whose rows may be
unread discards the connection instead of draining it (ADR-0003 Decision 5, amended 2026-12-01).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncGenerator, AsyncIterator, Iterable
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from math import isfinite
from typing import Any, NoReturn
from uuid import UUID

import asyncmy
import asyncmy.converters
from asyncmy.constants.SERVER_STATUS import SERVER_STATUS_NO_BACKSLASH_ESCAPES
from asyncmy.cursors import SSCursor
from django.db import InterfaceError, ProgrammingError

from asyncopation.drivers.base import ExecResult, Params
from asyncopation.drivers.mysql.errors import (
    _STATEMENT_ONLY_ERRORS,
    _DrainAbandoned,
    keeps_connection,
    raise_translated,
)
from asyncopation.drivers.mysql.settings import SqlLiteral, quoted_bytes

type Row = tuple[Any, ...]

_RECOVERY_TIMEOUT = 5.0  # seconds to drain / roll back before the connection is discarded

logger = logging.getLogger("asyncopation.drivers.mysql")

_RELEASED_MESSAGE = "the connection was returned to the pool and can no longer be used"


class _ReleasedConnection:
    """Stands in for the raw connection once it went back to the pool (ADR-0001 rule 5 spirit)."""

    __slots__ = ()

    def __getattr__(self, name: str) -> NoReturn:
        raise InterfaceError(_RELEASED_MESSAGE)


_RELEASED: Any = _ReleasedConnection()


class MySQLConnection:
    """One borrowed connection. Errors are translated only around driver I/O."""

    __slots__ = (
        "_autocommit_off",
        "_draining",
        "_exhausted",
        "_in_transaction",
        "_open_cursors",
        "_raw",
        "_server_side_cursors",
        "_status_stale",
    )

    def __init__(self, raw: asyncmy.Connection, *, server_side_cursors: bool) -> None:
        self._raw: Any = raw  # asyncmy's stubs type rowcount/lastrowid as `object`
        self._open_cursors: list[Any] = []  # stream cursors not closed yet (normally one)
        self._exhausted: list[Any] = []  # open stream cursors whose last read reached the end
        self._draining = 0  # stream closes under way (a task may be reading)
        self._server_side_cursors = server_side_cursors
        self._in_transaction = False  # begin() was called and not yet ended by commit/rollback
        # an error reply carries no status flags: see _resume_transaction
        self._status_stale = False
        self._autocommit_off = False  # `SET autocommit = 0` after a server-ended transaction

    # ------------------------------------------------------------------ statements
    async def fetch_all(self, sql: str, params: Params) -> list[Row]:
        self._check_no_stream()
        cursor = self._raw.cursor()
        query = _format(self._raw, cursor, sql, params)  # client side errors: connection untouched
        await self._resume_transaction()
        try:
            async with cursor:
                await cursor.execute(query)
                return list(await cursor.fetchall()) if cursor.description else []
        except Exception as exc:
            await self._fail(exc)

    async def execute(self, sql: str, params: Params) -> ExecResult:
        self._check_no_stream()
        cursor = self._raw.cursor()
        query = _format(self._raw, cursor, sql, params)
        await self._resume_transaction()
        try:
            async with cursor:
                await cursor.execute(query)
                if cursor.description:  # a result set (MariaDB ``RETURNING``): no lastrowid
                    columns = tuple(column[0] for column in cursor.description)
                    rows = list(await cursor.fetchall())
                    return ExecResult(rowcount=cursor.rowcount, rows=rows, columns=columns)
                return ExecResult(rowcount=cursor.rowcount, lastrowid=cursor.lastrowid)
        except Exception as exc:
            await self._fail(exc)

    async def execute_many(self, sql: str, batch: Iterable[Params]) -> ExecResult:
        """Run ``sql`` once per parameter set; an ``INSERT`` / ``REPLACE ... VALUES (...)`` is
        rewritten into multi-row statements (ADR-0003 Decision 5, amendment of 2026-11-26).

        The driver owns the batch: every set is prepared, charset-checked, formatted and
        encoded before the first byte is sent, so a client side error (a bad set or key, a NaN, a lone
        surrogate) applies nothing and does no round trip. A server error on a later statement
        leaves the earlier ones applied, as with mysqlclient. A ``RETURNING`` result is not
        collected.
        """
        self._check_no_stream()
        statements = _plan_batch(self._raw, sql, batch)
        if not statements:
            return ExecResult(rowcount=0)
        await self._resume_transaction()
        try:
            async with self._raw.cursor() as cursor:
                rowcount = 0
                for statement in statements:
                    await cursor.execute(statement)
                    rowcount += cursor.rowcount
                return ExecResult(rowcount=rowcount)
        except Exception as exc:
            await self._fail(exc)

    @asynccontextmanager
    async def stream(
        self, sql: str, params: Params, chunk: int
    ) -> AsyncGenerator[AsyncIterator[list[Row]]]:
        self._check_no_stream()
        unbuffered = self._server_side_cursors
        cursor = self._raw.cursor(SSCursor if unbuffered else None)
        query = _format(self._raw, cursor, sql, params)
        await self._resume_transaction()
        if unbuffered:
            # A buffered cursor read its result set when it ran (only a call's further results,
            # read by its close, may follow).
            self._open_cursors.append(cursor)
        failed = False
        abandoned = cancelled = False
        try:
            try:
                await cursor.execute(query)
            except Exception as exc:
                await self._fail(exc)
            try:
                yield self._chunks(cursor, chunk)  # the caller's body is not wrapped
            except BaseException as exc:
                abandoned = True  # the rest of the result set is not wanted
                cancelled = isinstance(exc, asyncio.CancelledError)
                raise
        except BaseException:
            # An error from the statement or the body wins over a failing close, except a close
            # that lost the transaction (``_DrainAbandoned``, a disconnect: the executor notes it
            # on the body's error).
            failed = True
            raise
        finally:
            await self._close_cursor(cursor, quiet=failed, abandoned=abandoned, cancelled=cancelled)

    async def _chunks(self, cursor: Any, chunk: int) -> AsyncIterator[list[Row]]:
        while True:
            if self._raw is _RELEASED:  # a stale iterator must not touch the next borrower
                raise InterfaceError(_RELEASED_MESSAGE)
            try:
                rows = await cursor.fetchmany(chunk)
            except Exception as exc:
                await self._fail(exc)
            if len(rows) < chunk and cursor in self._open_cursors and cursor not in self._exhausted:
                # a short read consumed the end of the result: nothing is left on the wire
                self._exhausted.append(cursor)
            if not rows:
                return
            yield list(rows)

    async def _close_cursor(
        self, cursor: Any, *, quiet: bool, abandoned: bool, cancelled: bool
    ) -> None:
        """Close a stream cursor; an unbuffered one drains its unread rows first.

        A cancelled body, or one that failed outside a transaction (``abandoned``), discards the
        connection at once (draining for a consumer that is gone only holds the connection) - an
        unbuffered one: a buffered cursor read its result set when it ran, so its close is never
        abandoned and reads only a call's further results, under the same bounds as a drain (a
        single SELECT leaves none, and discarding would cost the connection for nothing). Every
        other close drains: inside a transaction with no total bound, because discarding would lose
        the transaction the caller goes on with (one WARNING once the drain passes
        ``_RECOVERY_TIMEOUT``, from a loop timer); outside one, and while the task is being
        cancelled, for at most ``_RECOVERY_TIMEOUT``. Past that bound the connection is discarded,
        and inside a transaction the close raises ``_DrainAbandoned`` (a disconnect: the
        transaction is lost), also when the body failed. A drain that fails with no body error
        raises the translated error as ``_fail`` does. After a body error (a quiet close) only
        the statement time limit or KILL QUERY (``_STATEMENT_ONLY_ERRORS``) keeps the connection,
        and with it a transaction (opened by ``begin()`` or with SQL); any other error discards
        the connection (a deadlock may have ended the transaction; maintainer decisions of
        2026-12-05), and inside a ``begin()`` transaction the close raises ``_DrainAbandoned``,
        for a buffered cursor too, which still reads the further results of a call that returned
        several (maintainer decision of 2026-12-06). Every close counts as draining while it
        runs, whatever the cursor. A cancelled statement or fetch already closed the connection
        (asyncmy); so did a ``rollback()`` of another task while this one drained, whose
        lost-connection error this close raises unless a body error propagates (ADR-0003
        Decision 5, amended 2026-12-01, revised 2026-12-05, 2026-12-06 and 2026-12-07).
        """
        raw = self._raw
        if raw is _RELEASED or not raw.connected:
            self._forget(cursor)
            return
        unbuffered = cursor in self._open_cursors  # a buffered cursor read its own rows
        in_transaction = self._in_transaction or raw.get_transaction_status()
        if (
            abandoned
            and unbuffered
            and cursor not in self._exhausted  # at its end: closing it reads nothing
            and (cancelled or not in_transaction)
        ):
            self._forget(cursor)
            self._abort()  # the rest of the result set is on the wire
            return
        bounded = not in_transaction or _cancelling()
        transport = getattr(raw, "_transport", None)  # aborted if the drain is given up
        warning = None
        try:
            # Any close may read (a buffered cursor's close reads the further results of a call
            # that returned several): while it runs, rollback() and reset() of another task drop
            # the connection instead of reading it as well (Decision 5 (d) and (e)).
            self._draining += 1
            if not bounded:
                warning = asyncio.get_running_loop().call_later(_RECOVERY_TIMEOUT, _warn_long_drain)
            async with asyncio.timeout(_RECOVERY_TIMEOUT if bounded else None):
                await cursor.close()
        except TimeoutError:
            self._forget(cursor)
            # asyncmy already closed the connection on the cancelled read (a graceful close that
            # waits for TLS close_notify): abort the transport it held.
            _abort_transport(transport)
            self._abort()  # the rest of the result set is still on the wire
            if in_transaction:
                raise _DrainAbandoned(_ABANDONED_MESSAGE) from None
            return
        except Exception as exc:
            self._forget(cursor)
            if not quiet:
                await self._fail(exc, raw=raw)  # `raw`: the pin may have released it meanwhile
            if keeps_connection(raw, exc) and _ends_the_statement_only(exc):
                # The server reported the error (the drain read its error packet). The statement
                # time limit or KILL QUERY ends the statement only, so the connection and any
                # transaction go on and the body's error wins. Any other server error may have
                # ended the transaction (a deadlock rolls the whole transaction back), which
                # nothing else would report: the caller would go on in a new one. It is lost
                # below; the connection is discarded either way (one rule, in or outside a
                # transaction).
                return
            await self._discard()
            if self._in_transaction:
                # The connection was lost, its protocol state is unknown, or the server ended the
                # drain with an error that may have ended the transaction (any error not listed
                # above), while a begin() transaction was on: it is lost, as for a drain given up,
                # whatever the cursor (maintainer decision of 2026-12-06). Not after a rollback()
                # of the owner ended the transaction by dropping the connection.
                raise _DrainAbandoned(_DRAIN_FAILED_MESSAGE) from exc
            return
        except BaseException:
            self._forget(cursor)
            _abort_transport(transport)  # a cancelled read may leave a result on the wire
            await self._discard()
            raise
        finally:
            self._draining -= 1
            if warning is not None:
                warning.cancel()
        self._forget(cursor)

    def _forget(self, cursor: Any) -> None:
        with suppress(ValueError):
            self._open_cursors.remove(cursor)
        with suppress(ValueError):
            self._exhausted.remove(cursor)

    # ------------------------------------------------------------------ transactions
    async def begin(self) -> None:
        # Autocommit stays on: BEGIN opens the transaction, COMMIT / ROLLBACK end it.
        self._check_no_stream()
        self._status_stale = False
        try:
            await self._raw.begin()
        except Exception as exc:
            await self._fail(exc)
        self._in_transaction = True

    async def commit(self) -> None:
        self._check_no_stream()
        self._in_transaction = False  # whatever the outcome, no transaction is left to resume
        self._status_stale = False
        try:
            await self._raw.commit()
            await self._restore_autocommit()
        except Exception as exc:
            # A failed COMMIT / SET autocommit leaves the session in an unknown transaction
            # state (a retry would commit implicitly): never reuse the connection.
            await self._fail(exc, discard=True)

    async def rollback(self) -> None:
        """ROLLBACK; with a stream still open (``Capabilities.rollback_discards_open_streams``) the
        connection is discarded instead of draining the stream, unless every open stream reached
        the end of its result (ADR-0003 Decision 5 (d)). The server rolls back when it reads the
        closed socket."""
        self._in_transaction = False
        self._status_stale = False
        raw = self._raw
        if not raw.connected:  # discarded after a cancel or disconnect: nothing to undo
            return
        if self._draining:
            # Another task is reading the rest of a stream, or a buffered cursor's close reads the
            # further results of a call (this check is the only guard then: a buffered cursor is
            # not in `_open_cursors`): aborting the transport ends that read and the transaction
            # without writing a byte (a COM_QUIT would interleave with it).
            self._abort()
            return
        if any(cursor not in self._exhausted for cursor in self._open_cursors):
            self._abort()  # asyncmy would drain the unread rows before the ROLLBACK
            return
        # At their end (the end of their only result set: a stream is one SELECT), so closing them
        # reads nothing more.
        for cursor in list(self._open_cursors):
            try:
                await cursor.close()
            except Exception as exc:
                self._forget(cursor)
                await self._fail(exc, discard=True)
            self._forget(cursor)
        try:
            await self._raw.rollback()
            await self._restore_autocommit()
        except Exception as exc:
            await self._fail(exc, discard=True)

    async def savepoint(self, sid: str) -> None:
        await self.execute(f"SAVEPOINT {_quote(sid)}", None)

    async def release_savepoint(self, sid: str) -> None:
        await self.execute(f"RELEASE SAVEPOINT {_quote(sid)}", None)

    async def rollback_to_savepoint(self, sid: str) -> None:
        await self.execute(f"ROLLBACK TO SAVEPOINT {_quote(sid)}", None)

    async def discard(self) -> None:
        self._abort()

    # ------------------------------------------------------------------ plumbing
    async def _resume_transaction(self) -> None:
        """Keep Django's ``autocommit = False`` semantics inside ``begin()``.

        The connection stays in autocommit mode and ``BEGIN`` opens the transaction, so when the
        server ends it by itself (a deadlock rollback, ``innodb_rollback_on_timeout``, a DDL
        statement's implicit commit) the following statements would silently autocommit and a
        later ``rollback()`` could not undo them. Django's sync backend runs with
        ``autocommit = 0`` and starts a new implicit transaction in that case; so does this, by
        switching the session to ``SET autocommit = 0`` (not a second ``BEGIN``, which would also
        release the locks of ``LOCK TABLES``) until ``commit()`` / ``rollback()`` / release switch
        it back. The status flag comes with every server reply, so no extra round trip reads it.
        """
        raw = self._raw
        if not self._in_transaction or self._autocommit_off:
            return  # not in a transaction, or the server starts every transaction itself
        try:
            if self._status_stale:
                # An error reply (a deadlock rolls the transaction back) does not update the
                # status flags asyncmy keeps; one cheap statement refreshes them.
                self._status_stale = False
                await raw.query("DO 0")
            if not raw.get_transaction_status():
                await raw.autocommit(False)
                self._autocommit_off = True
        except Exception as exc:
            await self._fail(exc)

    async def _restore_autocommit(self) -> None:
        if self._autocommit_off:
            await self._raw.autocommit(True)
            self._autocommit_off = False  # a failure discards the connection (see commit())

    def _check_no_stream(self) -> None:
        """One statement or stream in flight (ADR-0001): a statement run while an unbuffered
        stream is open would make asyncmy drain and drop the stream's remaining rows silently."""
        if self._open_cursors:
            raise InterfaceError(
                "a stream is still open on this connection; finish it before running another "
                "statement (or set DISABLE_SERVER_SIDE_CURSORS)"
            )

    async def _fail(self, exc: Exception, *, discard: bool = False, raw: Any = None) -> NoReturn:
        """Discard a connection that may be unusable (see ``keeps_connection``), then re-raise
        ``exc`` as its ``django.db`` class. ``raw`` is the raw connection the failed call used,
        when the wrapper may have been released since."""
        try:
            self._status_stale = self._in_transaction  # the server may have ended the transaction
            if discard or not keeps_connection(self._raw if raw is None else raw, exc):
                await self._discard()
            raise_translated(exc)
        finally:
            del exc  # no reference cycle through its traceback (see `raise_as`)

    async def reset(self) -> None:
        """Called when the connection goes back to the pool: end any open transaction and stream.

        asyncmy's pool drops a connection released inside a transaction, which would cost a
        reconnect for a plain ``BEGIN`` left open, so it is rolled back here first. A stream still
        open is closed (draining its rows); if that fails the connection is discarded.
        """
        raw = self._raw
        cursors, self._open_cursors = self._open_cursors, []
        self._exhausted = []
        self._in_transaction = False
        self._status_stale = False
        if not raw.connected:
            return
        if self._draining:
            # Another task still reads a stream of this connection (the pin exit's wait for it
            # was cancelled): it must not go back to the pool in use, nor be read here as well.
            self._abort()
            return
        try:
            async with asyncio.timeout(_RECOVERY_TIMEOUT):
                for cursor in cursors:
                    await cursor.close()
                if raw.get_transaction_status():
                    await raw.rollback()
                await self._restore_autocommit()
        except Exception:
            # The body's outcome (including a CancelledError) must win over a failed cleanup.
            await self._discard()
        except BaseException:
            await self._discard()
            raise

    def release(self) -> None:
        """The connection is back in the pool: any further use raises ``InterfaceError``."""
        self._raw = _RELEASED

    def _abort(self) -> None:
        """Drop the connection at once while a result may still be on the wire: the transport is
        aborted (no ``COM_QUIT``, no TLS close_notify exchange that would wait for the rest of the
        result), so a task reading it fails at once and the server rolls back when it notices
        (ADR-0003 Decision 5 (d))."""
        raw = self._raw
        with suppress(Exception):  # a released connection raises on any attribute
            _abort_transport(getattr(raw, "_transport", None))
        with suppress(Exception):
            raw.close()

    async def _discard(self) -> None:
        # Errors while closing are irrelevant; a CancelledError must still propagate, and the
        # transport is closed even then (a cancelled COM_QUIT must not leave the socket open).
        raw = self._raw
        try:
            with suppress(Exception):
                await raw.ensure_closed()
        finally:
            with suppress(Exception):
                raw.close()


def _ends_the_statement_only(exc: Exception) -> bool:
    """A server error after which the transaction is known to go on (ADR-0003 Decision 5 (d))."""
    return bool(exc.args) and exc.args[0] in _STATEMENT_ONLY_ERRORS


_DRAIN_FAILED_MESSAGE = (
    "closing a stream left open inside a transaction failed; the connection was discarded and "
    "the transaction rolled back"
)
_ABANDONED_MESSAGE = (
    "a stream left open inside a transaction was not closed within the bound while its task was "
    "being cancelled; the connection was discarded and the transaction rolled back"
)


def _abort_transport(transport: Any) -> None:
    """Abort an asyncio transport (no TLS close_notify exchange); errors are irrelevant."""
    if transport is not None:
        with suppress(Exception):
            transport.abort()


def _cancelling() -> bool:
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


def _warn_long_drain() -> None:
    logger.warning(
        "asyncopation: closing a MySQL/MariaDB stream left open inside a transaction "
        "has taken more than %s s; it goes on until the result ends (bound the query with "
        "slicing or LIMIT when a loop may stop early)",
        _RECOVERY_TIMEOUT,
    )


_BINARY_TYPES = (bytes, bytearray, memoryview)
_SET_TYPES = (set, frozenset)
_SEQUENCE_TYPES = (tuple, list, *_SET_TYPES)
_NO_BACKSLASH_ESCAPES = SERVER_STATUS_NO_BACKSLASH_ESCAPES
_INTRODUCER = "_binary "
# asyncmy's names of the Python codecs for utf8mb4 / utf8mb3 and for latin1. In both, a quote or a
# backslash byte is never part of another character, so raw bytes can be escaped with backslashes.
_QUOTED_BYTES_ENCODINGS = frozenset({"utf8", "cp1252"})
# The exact types asyncmy's encoders know (it looks encoders up by `type(value)`, so a subclass
# such as an `IntegerChoices` member is not found and would be escaped as a string).
_EXACT_LITERAL_TYPES = frozenset(
    {str, int, bool, float, Decimal, date, datetime, time, timedelta, UUID, type(None)}
)


def _prepare_params(params: Params, raw: Any) -> Params:
    """Make parameters safe for asyncmy's escaping; ``params`` is a tuple, list or dict.

    asyncmy's escaping does not know every value Django passes: a ``list`` inside a parameter
    (``IN %s``) and a ``bytearray`` / ``memoryview`` fail, so they become a ``tuple`` / ``bytes``;
    a ``set`` / ``frozenset`` of strings becomes one comma-joined string and any other set raises
    ``TypeError`` (as mysqlclient); a subclass of ``int``, ``float`` or ``Decimal`` (an
    ``IntegerChoices`` member) becomes its text, which is quoted, as mysqlclient does. Only the
    exact types ``tuple``, ``list``, ``set`` and ``frozenset`` are containers (mysqlclient tests
    ``type(o) is ...``): a subclass (a namedtuple) is sent as its quoted ``str()``. Backslash
    escaping of raw bytes is right only while the session has no ``sql_mode``
    ``NO_BACKSLASH_ESCAPES`` and its charset is UTF-8 or latin1 (``_QUOTED_BYTES_ENCODINGS``). In
    every other session the values are rendered here as literals
    (``SqlLiteral``): ``_binary X'..'`` for binary values, which reads the same in every charset and mode,
    and the connection's own escaping, which follows the mode, for strings. With UTF-8 and latin1 a binary
    value stays a quoted literal (``encode_bytes``), because a hex literal doubles the wire size, so
    a blob close to ``max_allowed_packet`` would stop fitting. A container without such values is
    returned as is.
    """
    hex_mode = (
        bool(raw.server_status & _NO_BACKSLASH_ESCAPES)
        or raw._encoding not in _QUOTED_BYTES_ENCODINGS
    )
    if isinstance(params, dict):
        for key in params:
            if isinstance(key, str) and not key.isascii():
                _strict(raw, key)  # an unused key is checked too, as mysqlclient encodes it
        if not any(_needs_preparing(v, hex_mode) for v in params.values()):
            return params
        return {k: _prepare(v, raw, hex_mode) for k, v in params.items()}
    if isinstance(params, tuple | list):
        if not any(_needs_preparing(v, hex_mode) for v in params):
            return params
        return tuple(_prepare(v, raw, hex_mode) for v in params)
    return params


def _needs_preparing(value: Any, hex_mode: bool) -> bool:
    kind = type(value)
    if kind is float:
        return not isfinite(value)  # rejected by `_prepare`
    if kind is str:
        return not value.isascii()  # checked by `_prepare`: a lone surrogate is rejected
    if kind in _EXACT_LITERAL_TYPES:
        return False
    if isinstance(value, _BINARY_TYPES):
        return hex_mode or kind is not bytes
    if kind in _SEQUENCE_TYPES:
        return True  # a list becomes a tuple; a tuple's items may need it too
    if isinstance(value, str):
        return kind is not str  # a str subclass (a `str, Enum` member) nested in a tuple would
        # be sent as its `str()`, not its value (asyncmy escapes an exact str with the mode)
    if isinstance(value, (int, float, Decimal, *_SEQUENCE_TYPES)):
        return True  # a subclass: sent as its quoted text
    # a type asyncmy has no encoder for is sent as its `str()`; prepared so that the text is checked
    # like every other string
    return True


def _check_finite(value: float) -> None:
    # mysqlclient rejects every non-finite float; asyncmy's escape_float only checks "inf" and
    # "nan", so "-inf" would reach the server as the SQL text `-infe0`.
    if not isfinite(value):
        raise ProgrammingError(f"{value!r} can not be used with MySQL")


def _prepare(value: Any, raw: Any, hex_mode: bool) -> Any:
    if not _needs_preparing(value, hex_mode):
        return value
    if type(value) is float:
        _check_finite(value)
    if type(value) is str:
        return _strict(raw, value)
    if hex_mode:
        return SqlLiteral(_render(raw, value))
    if isinstance(value, _BINARY_TYPES):
        return bytes(value)
    kind = type(value)
    if kind in _SET_TYPES:
        return _strict(raw, _set_text(value))
    if kind in _SEQUENCE_TYPES:
        return tuple(_prepare_item(v, raw, hex_mode) for v in value)
    if isinstance(value, str):
        return _strict(raw, str.__str__(value))  # the value itself, as an exact str
    return _strict(raw, _as_text(value))


def _prepare_item(value: Any, raw: Any, hex_mode: bool) -> Any:
    prepared = _prepare(value, raw, hex_mode)
    # Inside a sequence without the introducer, as mysqlclient renders it.
    return SqlLiteral(quoted_bytes(prepared)) if type(prepared) is bytes else prepared


def _set_text(value: Any) -> str:
    """A ``set`` of strings is one comma-joined string literal (a ``SET`` column value), as with
    mysqlclient (``Connection._set_literal``); any other element is a ``TypeError``."""
    if not all(isinstance(v, str) for v in value):
        raise TypeError("set elements must be strings")
    return ",".join(value)


def _as_text(value: Any) -> str:
    """A subclass of ``int``, ``float``, ``Decimal``, ``tuple``, ``list`` or ``set`` -> its text,
    which gets quoted.

    mysqlclient has no encoder for a subclass either and falls back to ``str(value)`` as a
    quoted string, so ``IntegerChoices.A`` is ``'1'`` and a NaN ``Decimal`` subclass is
    ``'NaN'`` (the server converts the string where a number is expected).
    """
    return str(value)


def _render(raw: Any, value: Any) -> str:
    """The SQL literal of ``value`` in a session where raw bytes cannot be escaped with backslashes
    (``_prepare_params``)."""
    kind = type(value)
    if kind is float:
        _check_finite(value)
    if kind not in _EXACT_LITERAL_TYPES:
        if isinstance(value, _BINARY_TYPES):
            return f"{_INTRODUCER}X'{bytes(value).hex()}'"  # bare, MySQL reads it as a number
        if kind in _SET_TYPES:
            return raw.literal(_strict(raw, _set_text(value)))
        if kind in _SEQUENCE_TYPES:
            return "(" + ",".join(_render(raw, v) for v in value) + ")"
        if not isinstance(value, str):
            # A type asyncmy has no encoder for: its text, checked and quoted.
            return "'" + raw.escape_string(_strict(raw, str(value))) + "'"
    if isinstance(value, str):
        _strict(raw, value)
    return raw.literal(value)  # follows the session's sql_mode (str, numbers, dates, ...)


def _format(raw: Any, cursor: Any, sql: str, params: Params) -> bytes:
    # Like Django's CursorWrapper: `params is None` means "no parameters" (no `%` processing).
    # Formatting and encoding are client side and happen before any I/O, so none of their errors
    # discards the connection: a bad placeholder or parameter count (`TypeError`) is a
    # `ProgrammingError` like with mysqlclient, a lone surrogate a `UnicodeEncodeError`.
    _strict(raw, sql)
    if params is None:
        return _encode(raw, sql)
    return _encode(raw, _format_prepared(cursor, sql, _prepare_params(params, raw)))


# Every conversion of a statement (`%%` is none), with the `_binary` introducer Django writes before it
# for a `BinaryField` value (`DatabaseOperations.binary_placeholder_sql`), in any case and
# with any blanks, also none.
_CONVERSION = re.compile(r"%%|(\b_binary\s*)?%[^%]", re.IGNORECASE)
_INTRODUCED = re.compile(r"\b_binary\s*%", re.IGNORECASE)
_NAMED_CONVERSION = re.compile(r"%%|\b_binary\s*(%\(([^()]*)\)s)", re.IGNORECASE)


def _without_second_introducer(sql: str, prepared: Params) -> Params:
    """A binary value is rendered with ``_binary`` in front; after an introducer in the statement that is
    a syntax error, so there the value is the bare literal, as mysqlclient renders it."""
    if not isinstance(prepared, tuple | list) or not _INTRODUCED.search(sql):
        return prepared
    values = list(prepared)
    conversions = [match for match in _CONVERSION.finditer(sql) if match[0] != "%%"]
    for position, (match, value) in enumerate(zip(conversions, prepared, strict=False)):
        if not match[1]:
            continue
        if type(value) is bytes:
            values[position] = SqlLiteral(quoted_bytes(value))
        elif type(value) is SqlLiteral:  # a string literal starts with a quote
            # With the blank kept: `_binary%s` must not become the name `_binaryX'..'`.
            values[position] = SqlLiteral(value.text.removeprefix(_INTRODUCER.rstrip()))
    return tuple(values)


def _without_named_introducers(sql: str, prepared: dict[str, Any]) -> str:
    """The same for named parameters. A name can occur with and without an introducer, so here the
    statement loses its introducer and the binary value keeps its own."""

    def conversion(match: re.Match[str]) -> str:
        value = prepared.get(match[2]) if match[1] else None
        introduced = type(value) is bytes or (
            type(value) is SqlLiteral and value.text.startswith(_INTRODUCER)
        )
        return match[1] if introduced else match[0]

    return _NAMED_CONVERSION.sub(conversion, sql)


def _format_prepared(cursor: Any, sql: str, prepared: Params) -> str:
    try:
        if isinstance(prepared, dict):
            return cursor.mogrify(_without_named_introducers(sql, prepared), prepared)
        return cursor.mogrify(sql, _without_second_introducer(sql, prepared))
    except TypeError as exc:
        raise ProgrammingError(str(exc)) from exc
    except asyncmy.errors.Error as exc:
        raise_translated(exc)


def _strict(raw: Any, text: str) -> str:
    """``text`` if the connection's charset can encode it. mysqlclient encodes strictly and raises
    ``UnicodeEncodeError`` before any I/O. ``quoted_bytes`` carries the raw bytes of a ``bytes``
    parameter as surrogates, so the formatted statement cannot be checked as a whole (a lone
    ``U+DC80`` would reach the server as the byte 0x80): every ``str`` that comes from the caller is."""
    if not text.isascii():
        text.encode(raw._encoding)
    return text


def _encode(raw: Any, text: str) -> bytes:
    """The bytes of ``text``, with those ``quoted_bytes`` carries as surrogates, so that the batch
    planner measures real sizes and asyncmy (which does not encode ``bytes`` again) sends exactly them."""
    return text.encode(raw._encoding, "surrogateescape")


# --------------------------------------------------------------------------- batches
# Adapted from asyncmy/cursors.pyx::RE_INSERT_VALUES and Cursor._do_execute_many @ 0.2.18
# (Apache-2.0, https://github.com/long2ice/asyncmy; itself derived from PyMySQL, MIT); notices in
# THIRD_PARTY_NOTICES.md. Checked against mysqlclient's behaviour (GPL-2.0, not copied).
# Changes: lazy head, possessive blanks (linear time), no `AS alias` in the tail (mysqlclient runs
# those per row), a planner that builds and encodes every statement before any I/O.
_MAX_STATEMENT_BYTES = 64 * 1024  # a rewritten INSERT is split before it grows past this
_PLACEHOLDER = r"(?:%s|%\([^()]*\)s)"
# `INSERT | REPLACE ... VALUES (placeholders only) [ON DUPLICATE ...]`; anything else (an `AS`
# alias, `INSERT ... SELECT`, an `UPDATE`) runs once per parameter set.
_ROW_SHAPE = re.compile(
    rf"\s*+((?:INSERT|REPLACE)\b.+?\bVALUES?\s*+)"
    rf"(\(\s*+{_PLACEHOLDER}\s*+(?:,\s*+{_PLACEHOLDER}\s*+)*\))"
    r"(\s*+(?:ON DUPLICATE\b.*)?);?\s*+\Z",
    re.IGNORECASE | re.DOTALL,
)


def _plan_batch(raw: Any, sql: str, batch: Iterable[Params]) -> list[bytes]:
    """Every statement ``execute_many`` runs, built (and encoded) before any I/O."""
    batch = list(batch)  # Django and psycopg accept any iterable; check and prepare need two passes
    if not batch:
        return []  # mysqlclient returns at `not args`, before it looks at the statement
    _strict(raw, sql)
    for params in batch:
        if params is not None and not isinstance(params, tuple | list | dict):
            raise ProgrammingError("the parameters of a batch must be tuples, lists or dicts")
    rows = [_prepare_params(p, raw) for p in batch]
    cursor = raw.cursor()
    shape = _ROW_SHAPE.match(sql) if rows and None not in rows else None
    if shape is None:
        return [
            _encode(raw, sql if row is None else _format_prepared(cursor, sql, row)) for row in rows
        ]
    head, template, tail = shape.groups()
    if "%" in head:
        head %= ()  # a literal '%' must be written '%%' there, as with mysqlclient
    head_bytes, tail_bytes = _encode(raw, head), _encode(raw, tail)
    groups = (_encode(raw, _format_prepared(cursor, template, row)) for row in rows)
    statements: list[bytes] = []
    current = bytearray(head_bytes)
    first = True
    for group in groups:
        if not first and len(current) + len(group) + len(tail_bytes) + 1 > _MAX_STATEMENT_BYTES:
            statements.append(bytes(current) + tail_bytes)
            current = bytearray(head_bytes)
            first = True
        if not first:
            current += b","
        current += group
        first = False
    statements.append(bytes(current) + tail_bytes)
    return statements


def _quote(sid: str) -> str:
    # Ported from django/db/backends/mysql/operations.py::quote_name @ 6.1.3 - unchanged.
    return sid if sid.startswith("`") and sid.endswith("`") else f"`{sid}`"

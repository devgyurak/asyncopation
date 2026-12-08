"""A quiet stream close (the body failed) whose drain the MySQL/MariaDB server ends with an error
packet, on a stand-in asyncmy connection (ADR-0003 Decision 5 (d), amended 2026-12-01, revised
2026-12-05 and 2026-12-06): only the statement time limit or KILL QUERY keeps the connection
(and the transaction); every other error loses them, whatever the cursor. Every function only
*observes*; the tests assert."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, cast

import asyncmy.errors

from asyncopation.drivers.mysql.connection import MySQLConnection
from tests.support.executors.ops import raised_by


class _Transport:
    def __init__(self) -> None:
        self.aborts = 0

    def abort(self) -> None:
        self.aborts += 1


class _Raw:
    """What `MySQLConnection._close_cursor` and `_discard` use of an asyncmy connection."""

    def __init__(self, *, server_in_transaction: bool) -> None:
        self.connected = True
        self._transport = _Transport()
        self._server_in_transaction = server_in_transaction
        self.queries: list[str] = []

    def get_transaction_status(self) -> bool:
        return self._server_in_transaction

    async def query(self, sql: str) -> None:
        self.queries.append(sql)

    async def ensure_closed(self) -> None:
        self.connected = False

    def close(self) -> None:
        self.connected = False


class _Cursor:
    def __init__(self, error: BaseException) -> None:
        self._error = error
        self.conn: MySQLConnection | None = None
        self.draining_seen: int | None = None  # the connection's drain count during the close

    async def close(self) -> None:
        self.draining_seen = None if self.conn is None else self.conn._draining
        raise self._error


# transaction= : (the driver's own flag, the server's status flag, the body abandoned the stream)
_TRANSACTIONS = {
    "begin": (True, True, True),
    # `begin()` after the server ended an earlier transaction: the session runs with
    # `autocommit = 0` and asyncmy's status flags are stale (it keeps only non-zero ones), so the
    # server's flag reads "not in a transaction" while the driver's says it is.
    "autocommit-off": (True, False, True),
    # opened with SQL: the driver does not know of it
    "sql": (False, True, True),
    # outside a transaction a failed body aborts the stream without draining, so a quiet close
    # outside one follows a failed statement instead (the body never ran): nothing is left on
    # the wire, and the close only reads the error
    "none": (False, False, False),
}
# error= : how the drain's error is built from `code`
_ERRORS = {
    "server": lambda code: asyncmy.errors.OperationalError(code, "the server ended the statement"),
    # synthetic: asyncmy raises InternalError for its own protocol faults, never with a server's
    # code; the close must tell a server report from those by class, not by the code
    "internal": lambda code: asyncmy.errors.InternalError(code, "a malformed packet"),
    "bare": lambda code: asyncmy.errors.OperationalError(),  # no errno at all
    # the close's read is cancelled (the task is cancelled while the close reads)
    "cancelled": lambda code: asyncio.CancelledError(),
}


@dataclass(frozen=True)
class QuietDrainError:
    error: BaseException | None
    discarded: bool
    statements: list[str]  # sent on the connection by the close
    draining: int  # once the close ended
    draining_while_closing: int | None
    transport_aborts: int
    cause_args: tuple[Any, ...]  # the args of the raised error's `__cause__` (empty without one)


async def quiet_drain_ended_by(
    code: int, *, transaction: str = "begin", error: str = "server", cursor: str = "unbuffered"
) -> QuietDrainError:
    """A stream close after a body error (quiet) whose drain fails with the server error `code`
    (`error="server"`), with an asyncmy `InternalError` carrying `code` (`"internal"`, not a
    server's report) or with an error carrying no errno (`"bare"`), or the close's read is
    cancelled (`"cancelled"`); inside a transaction opened by `begin()` (`transaction="begin"`),
    by `begin()` after the server ended an earlier one (`"autocommit-off"`, see `_TRANSACTIONS`),
    with SQL, which the driver does not know of (`"sql"`), or outside one (`"none"`).
    `cursor="buffered"` closes a buffered cursor, which read its own result set when it ran (its
    close reads the further results of a call that returned several)."""
    driver_flag, server_flag, abandoned = _TRANSACTIONS[transaction]
    raw = _Raw(server_in_transaction=server_flag)
    conn = MySQLConnection(cast(Any, raw), server_side_cursors=True)  # a stand-in
    conn._in_transaction = driver_flag
    conn._autocommit_off = transaction == "autocommit-off"
    stand_in = _Cursor(_ERRORS[error](code))
    stand_in.conn = conn
    conn._open_cursors.extend({"unbuffered": [stand_in], "buffered": []}[cursor])
    raised = await raised_by(
        conn._close_cursor(stand_in, quiet=True, abandoned=abandoned, cancelled=False)
    )
    cause = None if raised is None else raised.__cause__
    cause_args = () if cause is None else cause.args
    return QuietDrainError(
        raised,
        not raw.connected,
        list(raw.queries),
        conn._draining,
        stand_in.draining_seen,
        raw._transport.aborts,
        cause_args,
    )

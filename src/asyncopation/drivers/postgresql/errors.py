"""psycopg3 exception translation and disconnect detection."""

from __future__ import annotations

import psycopg
import psycopg_pool

from asyncopation.drivers.passwords import is_password_error

# SQLSTATE 08xxx (connection exception) is handled by class; these are the server-side session
# terminations with their own class: admin/crash shutdown, dropped database, idle session timeout
# and idle-in-transaction timeout. Any error the server flags FATAL ends the session as well.
_DISCONNECT_SQLSTATES = frozenset({"57P01", "57P02", "57P03", "57P04", "57P05", "25P03"})
_POOL_ERRORS = (psycopg_pool.PoolTimeout, psycopg_pool.PoolClosed, psycopg_pool.TooManyRequests)


def is_disconnect(exc: BaseException) -> bool:
    """True when ``exc`` (raw psycopg, or its mapped Django form) means the connection is gone."""
    if is_password_error(exc):
        return False
    raw = exc if isinstance(exc, psycopg.Error) else exc.__cause__
    if not isinstance(raw, psycopg.Error) or isinstance(raw, _POOL_ERRORS):
        return False
    sqlstate = raw.sqlstate
    if isinstance(raw, psycopg.OperationalError) and (
        sqlstate is None or sqlstate.startswith("08")
    ):
        # No SQLSTATE: the failure happened client side (connection closed / lost mid-protocol).
        return True
    return sqlstate in _DISCONNECT_SQLSTATES or raw.diag.severity_nonlocalized == "FATAL"

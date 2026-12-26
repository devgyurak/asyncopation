"""Django's Oracle cursor around one of an ``AsyncConnection``, with LOB columns fetched as text and bytes."""

from __future__ import annotations

from contextlib import suppress
from typing import Any

import oracledb

from asyncopation._django.oracle_params import OracleCursor

# A LOB column is fetched with its row, as one of these types. An `AsyncLOB` would have to be awaited, which Django's
# converters cannot do. It also leaves an `IS JSON` column as text, as Django needs it (ADR-0024 Decision 4).
_LONG_TYPES: dict[Any, Any] = {
    oracledb.DB_TYPE_CLOB: oracledb.DB_TYPE_LONG,
    oracledb.DB_TYPE_NCLOB: oracledb.DB_TYPE_LONG_NVARCHAR,
    oracledb.DB_TYPE_BLOB: oracledb.DB_TYPE_LONG_RAW,
}


class Cursor(OracleCursor):
    """Closed at the end of a ``with`` block, which sends nothing. On a connection that is gone that does nothing, where
    python-oracledb's own ``with`` raises DPY-1001 in place of the error, or the cancel, that ended the block."""

    lob_types = _LONG_TYPES

    def __enter__(self) -> Cursor:
        return self

    def __exit__(self, *exc_info: object) -> None:
        with suppress(Exception):
            self.cursor.close()

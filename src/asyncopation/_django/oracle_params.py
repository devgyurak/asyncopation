"""Django's parameter and value code for Oracle, for ``asyncopation.drivers.oracle`` only (ADR-0024 Decision 4).

``FormatStylePlaceholderCursor`` turns ``%s`` into ``:argN``, wraps the parameters (``OracleParam``), finds their input
sizes and converts numbers. All of that is synchronous and sends nothing, so it is used as it is, around a cursor of an
``AsyncConnection``. Its ``execute()`` and ``executemany()`` are not used: they do not await.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, ClassVar

from django.db.backends.oracle.base import FormatStylePlaceholderCursor
from django.db.backends.oracle.utils import BoundVar, dsn  # ty: ignore[missing-module-member]
from django.db.backends.utils import truncate_name

__all__ = [
    "LIKE_TEST_SQL",
    "SESSION_SQL",
    "SESSION_SQL_UTC",
    "BoundVar",
    "OracleCursor",
    "ServerFeatures",
    "dsn",
    "quote_name",
    "returned_rows",
]

# Ported from django/db/backends/oracle/base.py::DatabaseWrapper.init_connection_state @ 6.1.4
# Changes: the statements only; the driver runs the first two on every new connection, and the last one once per `open()`.
# The territory comes first: it sets the date formats of its own.
_TERRITORY = "ALTER SESSION SET NLS_TERRITORY = 'AMERICA'"
_FORMATS = (
    "ALTER SESSION SET NLS_DATE_FORMAT = 'YYYY-MM-DD HH24:MI:SS'"
    " NLS_TIMESTAMP_FORMAT = 'YYYY-MM-DD HH24:MI:SS.FF'"
)
SESSION_SQL = (_TERRITORY, _FORMATS)
SESSION_SQL_UTC = (_TERRITORY, f"{_FORMATS} TIME_ZONE = 'UTC'")
LIKE_TEST_SQL = "SELECT 1 FROM DUAL WHERE DUMMY LIKE TRANSLATE(%s USING NCHAR_CS) ESCAPE TRANSLATE('\\' USING NCHAR_CS)"


@dataclass(frozen=True, slots=True)
class ServerFeatures:
    """The one feature Django's parameter code asks the wrapper for: whether the server has a boolean type (23c)."""

    supports_boolean_expr_in_select_clause: bool

    @property
    def features(self) -> ServerFeatures:
        """``database.features``, as Django's cursor reads it."""
        return self


# Ported from django/db/backends/oracle/base.py::FormatStylePlaceholderCursor.execute, FormatStylePlaceholderCursor.executemany @ 6.1.4
# Changes: they return what is sent instead of sending it; the caller checks for an empty batch.
class OracleCursor(FormatStylePlaceholderCursor):
    """Django's cursor around one of an ``AsyncConnection``: prepares statements, and never runs one."""

    lob_types: ClassVar[Mapping[Any, Any]] = {}
    """The types the driver fetches LOB columns as."""

    @classmethod
    def _output_type_handler(
        cls, cursor: Any, name: Any, default_type: Any, length: Any, precision: Any, scale: Any
    ) -> Any:
        """Django's, but for the ``lob_types``. (Bound to the class: bound to ``self`` it would be a reference cycle.)"""
        lob_type = cls.lob_types.get(default_type)
        if lob_type is not None:
            return cursor.var(lob_type, arraysize=cursor.arraysize)
        django: Any = FormatStylePlaceholderCursor
        return django._output_type_handler(cursor, name, default_type, length, precision, scale)

    def prepared(self, sql: str, params: Any) -> tuple[str, Any]:
        """The statement and the parameters for ``execute()``; the cursor has the input sizes."""
        sql, wrapped = self._fix_for_params(sql, params, unify_by_values=True)
        self._guess_input_sizes([wrapped])
        return sql, self._param_generator(wrapped)

    def prepared_many(self, sql: str, batch: Iterable[Any]) -> tuple[str, list[Any]]:
        """The same for ``executemany()``. ``batch`` has at least one set of parameters."""
        sets = iter(batch)
        sql, first = self._fix_for_params(sql, next(sets))
        wrapped = [first, *(self._format_params(params) for params in sets)]
        self._guess_input_sizes(wrapped)
        return sql, [self._param_generator(params) for params in wrapped]


# Ported from django/db/backends/oracle/operations.py::DatabaseOperations.fetch_returned_rows @ 6.1.4
# Changes: finds the variables among the parameters, and None without one.
def returned_rows(params: Any) -> list[tuple[Any, ...]] | None:
    """The rows of ``RETURNING ... INTO``, which come back through the variables among ``params``."""
    variables = [param for param in params or () if isinstance(param, BoundVar)]
    return (
        list(zip(*(variable.get_value() for variable in variables), strict=True))
        if variables
        else None
    )


# Ported from django/db/backends/oracle/operations.py::DatabaseOperations.quote_name @ 6.1.4
# Changes: a function; the names are those of savepoints, so a `%` is not doubled.
def quote_name(name: str) -> str:
    if not name.startswith('"') and not name.endswith('"'):
        name = f'"{truncate_name(name, 30)}"'
    return name.upper()

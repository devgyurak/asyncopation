"""Django's Oracle cursor beside ours, on python-oracledb's place holders for a connection: what each would send."""

from __future__ import annotations

import datetime
from decimal import Decimal
from typing import Any

import oracledb
from django.db.backends.oracle.base import FormatStylePlaceholderCursor
from django.db.backends.oracle.utils import Oracle_datetime
from django.utils import timezone

from asyncopation._django.oracle_params import BoundVar, ServerFeatures
from asyncopation.drivers.oracle.cursor import Cursor
from harness.catalog.models import Book

AWARE = datetime.datetime(2026, 12, 27, 1, 2, 3, 4, tzinfo=timezone.get_fixed_timezone(540))
STATEMENTS: dict[str, tuple[str, Any]] = {
    "none": ("SELECT 1 FROM DUAL", None),
    "none, with a percent sign": ("SELECT '%' FROM DUAL", None),
    "empty": ("SELECT '%%' FROM DUAL", ()),
    "equal values": ("SELECT %s, %s, %s FROM DUAL", (1, "a", 1)),
    "equal values of other types": ("SELECT %s, %s, %s FROM DUAL", (1, True, Decimal(1))),
    "a trailing semicolon": ("SELECT %s FROM DUAL;", [1]),
    "a trailing slash": ("BEGIN NULL; END;/", None),
    "names": ("SELECT %(a)s, %(b)s FROM DUAL", {"a": "x", "b": AWARE}),
    "dates": ("SELECT %s, %s, %s FROM DUAL", [AWARE, AWARE.date(), datetime.timedelta(1)]),
    "a date of Django's": ("SELECT %s FROM DUAL", [Oracle_datetime(2026, 1, 2)]),
    "long text": ("SELECT %s, %s FROM DUAL", ["가" * 1400, "a" * 4000]),
    "bytes and nothing": ("SELECT %s, %s, %s FROM DUAL", [b"\xff", None, ""]),
    "booleans": ("SELECT %s, %s FROM DUAL", [True, False]),
}
BATCHES: dict[str, tuple[str, list[Any]]] = {
    "rows": ("INSERT INTO t VALUES (%s, %s)", [(1, "a"), (1, "가" * 1400)]),
    "names": ("INSERT INTO t VALUES (%(a)s)", [{"a": 1}, {"a": True}]),
    "sizes of a later row": ("INSERT INTO t VALUES (%s, %s);", [(None, 1), (AWARE, 2)]),
}


class _Raw:
    """A cursor that keeps what it is told to send."""

    def __init__(self) -> None:
        self.arraysize = 100
        self.outputtypehandler: Any = None
        self.sizes: Any = None
        self.sent: Any = None

    def setinputsizes(self, *args: Any, **kwargs: Any) -> None:
        self.sizes = (args, kwargs)

    def var(self, kind: Any, **options: Any) -> Any:
        return (kind, options)

    def execute(self, sql: str, params: Any) -> None:
        self.sent = (sql, params)

    executemany = execute


class _Connection:
    def cursor(self) -> _Raw:
        return _Raw()


def _cursors(boolean: bool) -> tuple[Any, Any]:
    features: Any = ServerFeatures(supports_boolean_expr_in_select_clause=boolean)
    django: Any = FormatStylePlaceholderCursor
    ours: Any = Cursor
    return django(_Connection(), features), ours(_Connection(), features)


def sent_by_both(name: str, boolean: bool) -> tuple[Any, Any]:
    """``(statement, parameters, input sizes)`` of Django and of ours."""
    sql, params = STATEMENTS[name]
    theirs, ours = _cursors(boolean)
    theirs.execute(sql, params)
    return (*theirs.cursor.sent, theirs.cursor.sizes), (
        *ours.prepared(sql, params),
        ours.cursor.sizes,
    )


def batch_of_both(name: str, boolean: bool) -> tuple[Any, Any]:
    sql, batch = BATCHES[name]
    theirs, ours = _cursors(boolean)
    theirs.executemany(sql, batch)
    return (*theirs.cursor.sent, theirs.cursor.sizes), (
        *ours.prepared_many(sql, batch),
        ours.cursor.sizes,
    )


def number_of_both(precision: int, scale: int, text: str) -> tuple[Any, Any]:
    """A NUMBER as each converts it, with its type."""
    results = []
    for cursor in _cursors(True):
        handler = cursor.cursor.outputtypehandler
        _kind, options = handler(cursor.cursor, "N", oracledb.NUMBER, 0, precision, scale)
        value = options["outconverter"](text)
        results.append((type(value), value))
    return results[0], results[1]


def lob_variable(kind: Any) -> Any:
    """The type our cursor fetches a LOB column as."""
    _theirs, ours = _cursors(True)
    return ours.cursor.outputtypehandler(ours.cursor, "L", kind, None, None, None)[0]


class _Variable:
    def __init__(self, values: list[Any]) -> None:
        self.values = values

    def getvalue(self) -> list[Any]:
        return self.values


def bound(field: str, *values: Any) -> Any:
    """A variable of ``RETURNING ... INTO`` after the statement has run."""
    variable = BoundVar(Book._meta.get_field(field))
    variable.bound_param = _Variable(list(values))
    return variable

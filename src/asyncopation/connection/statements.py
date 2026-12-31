"""What a SQL text does, by its keywords: for the check on Django's connections (ADR-0016 Decision 4).

No parser. What is not recognised counts as a write.
"""

from __future__ import annotations

import re
from typing import Any, Literal

__all__ = ["statement_kind", "table_read"]

type Kind = Literal["read", "write", "control"]

# A comment, or a literal or quoted name (group 1): what is in it is no keyword.
_NO_KEYWORDS = re.compile(
    r"""--[^\n]*|/\*.*?\*/|('(?:[^'\\]|\\.|'')*'|"(?:[^"\\]|\\.|"")*"|`[^`]*`)""", re.DOTALL
)
_FIRST_WORD = re.compile(r"[\s(]*([A-Za-z]+)")
_READS = frozenset(
    {"SELECT", "WITH", "VALUES", "TABLE", "SHOW", "EXPLAIN", "DESCRIBE", "DESC", "DECLARE", "FETCH"}
)
_CONTROL = frozenset(
    {"SAVEPOINT", "RELEASE", "ROLLBACK", "COMMIT", "BEGIN", "START", "SET", "RESET", "CLOSE"}
)
_ORACLE_SET = re.compile(r"\s*ALTER\s+SESSION\b", re.IGNORECASE)  # settings, as `SET` elsewhere
# MariaDB: `SET STATEMENT max_statement_time=1 FOR <statement>` and `ANALYZE [FORMAT=JSON] <statement>`,
# which runs a statement and explains it (`ANALYZE TABLE`, and PostgreSQL's `ANALYZE t`, write statistics).
_PREFIX = re.compile(
    r"\A\s*(?:SET\s+STATEMENT\b.*?\bFOR\b|ANALYZE\s+(?:FORMAT\s*=\s*\w+\s+)?(?=[\s(]*(?:SELECT|WITH)\b))",
    re.IGNORECASE | re.DOTALL,
)
# In a statement that starts like a read: a row lock, `SELECT ... INTO`, a write in a CTE or below EXPLAIN.
_WRITES_OR_LOCKS = re.compile(
    r"\bINTO\b|\bDELETE\b|\bUPDATE\s.*?\bSET\b"
    r"|\bFOR\s+(?:NO\s+KEY\s+)?UPDATE\b|\bFOR\s+(?:KEY\s+)?SHARE\b|\bLOCK\s+IN\s+SHARE\s+MODE\b",
    re.IGNORECASE | re.DOTALL,
)
# Below `EXPLAIN ANALYZE` only: `SHOW CREATE TABLE` reads, and a column may be called `refresh`.
_EXPLAINED_WRITES = re.compile(r"\b(?:CREATE|REFRESH|EXECUTE)\b", re.IGNORECASE)
# Not `FROM unnest(...)` nor `EXTRACT(YEAR FROM NOW())`: a name before a bracket is a function. DUAL is Oracle's
# table of one row for a `SELECT` without a table: the one beside it counts.
_TABLE = re.compile(
    r"""(?:\bFROM\s+(?:DUAL\b\s*+(?:\w*+\s*+,\s*+|(?:\w++\s++){0,4}?JOIN\s++))*|\A\s*TABLE\s+)"""
    r"""("[^"]+"|`[^`]+`|[\w.]++(?!\s*\())""",
    re.IGNORECASE,
)
_TABLE_WITH_DUAL = re.compile(
    r"""(?:\bFROM\s+|\A\s*TABLE\s+)("[^"]+"|`[^`]+`|[\w.]++(?!\s*\())""", re.IGNORECASE
)
# What Django reads about the server when it connects (`contrib.postgres`: the OIDs of hstore and citext).
_CATALOG = re.compile(r"pg_|information_schema\b|performance_schema\b", re.IGNORECASE)


def _text(sql: Any) -> str | None:
    if isinstance(sql, str):
        return sql
    if isinstance(sql, (bytes, bytearray)):
        return bytes(sql).decode(errors="replace")
    as_string = getattr(sql, "as_string", None)  # psycopg's Composable
    return as_string(None) if as_string is not None else None


def statement_kind(sql: Any) -> Kind:
    """``"read"`` for a text that only reads and takes no row lock, ``"control"`` for transaction control and
    session settings, ``"write"`` for everything else, also for what is not recognised. Of several
    statements in one text the strictest decides."""
    text = _text(sql)
    if text is None:
        return "write"
    bare = _NO_KEYWORDS.sub(lambda found: " q " if found[1] else " ", text)
    kinds = {_kind(statement) for statement in bare.split(";") if statement.strip()}
    if "write" in kinds or not kinds:
        return "write"
    return "read" if "read" in kinds else "control"


def _kind(statement: str) -> Kind:
    statement = _PREFIX.sub("", statement, count=1)
    first = _FIRST_WORD.match(statement)
    word = first[1].upper() if first is not None else ""
    if word in _CONTROL or _ORACLE_SET.match(statement) is not None:
        return "control"
    if word == "EXPLAIN" and _EXPLAINED_WRITES.search(statement) is not None:
        return "write"
    return "read" if word in _READS and _WRITES_OR_LOCKS.search(statement) is None else "write"


def table_read(sql: Any, vendor: str = "") -> str:
    """The first table a read names, as it is written there; ``""`` without one (`SELECT VERSION()`) and for a
    catalog of the server. ``vendor`` is the one of Django's connection: PostgreSQL knows no DUAL, so a table of that
    name is one of the project."""
    text = _text(sql) or ""
    if vendor == "postgresql":
        first = next((found[1] for found in _TABLE_WITH_DUAL.finditer(text)), "")
    else:
        names = (found[1] for found in _TABLE.finditer(text))
        first = next((name for name in names if name.upper() != "DUAL"), "")
    return "" if _CATALOG.match(first) else first

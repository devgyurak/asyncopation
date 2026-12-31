"""Server facts a compile-only wrapper needs, probed asynchronously elsewhere (ADR-0004/0008)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ServerInfo:
    """Base of the per-backend server info; backends add their own fields."""


@dataclass(frozen=True, slots=True)
class PostgreSQLServerInfo(ServerInfo):
    """``pg_version`` as psycopg reports it, e.g. ``170002`` for 17.2."""

    pg_version: int


@dataclass(frozen=True, slots=True)
class MySQLServerInfo(ServerInfo):
    """The six values Django reads once per server into ``DatabaseWrapper.mysql_server_data``.

    ``version`` is ``SELECT VERSION()`` (``"8.4.3"``, ``"11.8.1-MariaDB-ubu2404"``), ``sql_mode`` the
    raw ``@@sql_mode`` string. The flags are what Django makes of the integers ``@@sql_auto_is_null``
    and ``@@lower_case_table_names`` and of ``CONVERT_TZ(...) IS NOT NULL``; the wrapper applies
    ``bool()`` to them, like Django does with the row.

    The #7 probe must pass ``VERSION()`` exactly as Django's own query gets it, not the version
    string of the connection handshake: a MariaDB handshake reports ``"5.5.5-10.11.6-MariaDB"``
    (a replication compatibility prefix), which Django's pattern reads as 5.5.5 (checked by
    ``tests/unit/compile/test_mysql_wrapper_injection.py``).

    Field order contract: the fields are in the order of the columns of Django's query
    (``VERSION(), @@sql_mode, @@default_storage_engine, @@sql_auto_is_null,
    @@lower_case_table_names, CONVERT_TZ(...) IS NOT NULL``). The probe builds the info by keyword
    from the driver's ``MySQLServerData`` (ADR-0008 Decision 5, amended 2026-11-26), so the order
    is not load-bearing for it any more, but ``tests/support/mysql_source_drift.py`` still pins it
    to the ``row[n]`` indexes in Django's ``mysql_server_data`` (a positional build stays possible).
    """

    version: str
    sql_mode: str
    default_storage_engine: str
    sql_auto_is_null: bool
    lower_case_table_names: bool
    has_zoneinfo_database: bool


@dataclass(frozen=True, slots=True)
class OracleServerInfo(ServerInfo):
    """What Django's Oracle backend learns from a connection before it can write SQL (ADR-0024).

    ``version`` is ``DatabaseWrapper.oracle_version``: the numbers of the driver's ``connection.version``
    (``(23, 26, 4, 0, 0)``). ``uses_likec`` is the outcome of Django's one test query: true when the server
    refuses its ``LIKE TRANSLATE(...)`` and pattern lookups have to use ``LIKEC``.
    """

    version: tuple[int, ...]
    uses_likec: bool = False

"""Compile-only wrapper vs Django's real wrapper: same SQL, no sync connection (ADR-0008)."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any
from unittest import mock

from django.db import connections, transaction
from django.db.models import Count
from django.db.models.sql import Query
from django.db.models.sql.compiler import SQLCompiler

from asyncopation.compile import mysql, postgresql
from asyncopation.compile.scope import compile_scope
from asyncopation.compile.server_info import (
    MySQLServerInfo,
    OracleServerInfo,
    PostgreSQLServerInfo,
    ServerInfo,
)
from harness.catalog.models import Book
from harness.settings import VENDOR
from tests.support.connect_counter import count_sync_connection_attempts
from tests.support.strategies import build_queryset

type Outcome = tuple[Any, ...]


@dataclass(frozen=True)
class Comparison:
    real: Outcome
    only: Outcome
    sync_attempts: int
    compilers: int = 0
    foreign_compilers: int = 0

    @property
    def verdict(self) -> tuple[Outcome, int, int, bool]:
        """(compile-only outcome, sync attempts, compilers bound to another connection, any built)."""
        return (self.only, self.sync_attempts, self.foreign_compilers, self.compilers > 0)

    @property
    def expected(self) -> tuple[Outcome, int, int, bool]:
        """What `verdict` must equal: the real outcome, no attempts, all compilers on the wrapper."""
        return (self.real, 0, 0, True)


class _Captured(Exception):
    def __init__(self, query: Any) -> None:
        self.query = query


def _capture(query: Any, *args: Any, **kwargs: Any) -> Any:
    raise _Captured(query)


def count_outer_query(build: Callable[[], Any]) -> Any:
    """The query Django compiles for `build().count()` (the outer `AggregateQuery` when sliced,
    distinct, annotated or combined; the annotated query itself otherwise)."""
    queryset = build()
    with mock.patch.object(Query, "get_compiler", _capture):
        try:
            queryset.query.get_count(using="default")
        except _Captured as captured:
            return captured.query
    raise AssertionError("count() never asked for a compiler")


def outcome(query: Any, alias: str) -> Outcome:
    try:
        result = query.get_compiler(using=alias).as_sql()
    except Exception as exc:
        return ("raises", type(exc).__name__)
    return _sql_outcome(result)


def _sql_outcome(result: Any) -> Outcome:
    """``("sql", sql, params, types)``; an insert compiler returns a list of such pairs.

    ``types`` are the exact classes of the parameters: ``1 == True`` and ``b"x" == bytearray(b"x")``,
    so comparing the values alone would not notice a wrapper that adapts a parameter differently.
    """
    if isinstance(result, list):
        return ("sql", *((sql, _comparable(params), _types(params)) for sql, params in result))
    sql, params = result
    return ("sql", sql, _comparable(params), _types(params))


def _types(params: Any) -> tuple[type, ...]:
    return tuple(type(param) for param in params)


def _comparable(params: Any) -> tuple[Any, ...]:
    """The params with identity-compared objects (a psycopg ``Jsonb``) replaced by their repr."""
    return tuple(
        param if type(param).__eq__ is not object.__eq__ else (type(param).__name__, repr(param))
        for param in params
    )


def server_info_of(real_wrapper: Any) -> ServerInfo:
    """The server facts Django's own wrapper learned from the live server (backend-aware)."""
    if VENDOR == "postgresql":
        return PostgreSQLServerInfo(pg_version=real_wrapper.pg_version)
    if VENDOR == "oracle":
        likec = real_wrapper.operators is real_wrapper._likec_operators
        return OracleServerInfo(real_wrapper.oracle_version, uses_likec=likec)
    return MySQLServerInfo(**real_wrapper.mysql_server_data)


def compile_wrapper_of(real_wrapper: Any, alias: str) -> Any:
    """The compile-only wrapper the registry builds for `real_wrapper`'s settings and server."""
    info = server_info_of(real_wrapper)
    if VENDOR == "postgresql":
        return postgresql.wrapper_for(alias, real_wrapper.settings_dict, info)  # ty: ignore[invalid-argument-type]
    if VENDOR == "oracle":
        from asyncopation.compile import oracle  # imports oracledb

        return oracle.wrapper_for(alias, real_wrapper.settings_dict, info)  # ty: ignore[invalid-argument-type]
    return mysql.wrapper_for(alias, real_wrapper.settings_dict, info)  # ty: ignore[invalid-argument-type]


def compare_compilation(
    build_query: Callable[[], Any], *, autocommit: bool = True, alias: str = "default"
) -> Comparison:
    """Compile `build_query()` on the real wrapper and on the compile-only wrapper in a scope."""
    real_query, only_query = build_query(), build_query()
    real_wrapper = connections[alias]
    wrapper = compile_wrapper_of(real_wrapper, alias)
    guard = contextlib.nullcontext() if autocommit else transaction.atomic(using=alias)
    with guard:
        real = outcome(real_query, alias)
    seen: list[Any] = []
    with (
        count_sync_connection_attempts() as counter,
        _record_compilers(seen),
        compile_scope(alias, wrapper, autocommit=autocommit),
    ):
        only = outcome(only_query, alias)
    foreign = sum(connection is not wrapper for connection in seen)
    return Comparison(real, only, counter.count, len(seen), foreign)


@contextlib.contextmanager
def _record_compilers(seen: list[Any]) -> Generator[None]:
    """Record the connection of every SQLCompiler constructed while active."""
    original = SQLCompiler.__init__

    def recording(self: Any, query: Any, connection: Any, *args: Any, **kwargs: Any) -> None:
        seen.append(connection)
        original(self, query, connection, *args, **kwargs)

    with mock.patch.object(SQLCompiler, "__init__", recording):
        yield


def query_of(spec: Any) -> Any:
    return build_queryset(spec).query


def outer_of(build: Callable[[], Any]) -> Any:
    return count_outer_query(build)


def exists_of(build: Callable[[], Any]) -> Any:
    return build().query.exists()


def sliced_books() -> Any:
    return Book.objects.order_by("pk")[:3]


def distinct_books() -> Any:
    return Book.objects.distinct()


def annotated_books() -> Any:
    return Book.objects.annotate(n_tags=Count("tags"))


def union_books() -> Any:
    return Book.objects.filter(pk__lt=5).union(Book.objects.filter(pk__gt=50))


def plain_books() -> Any:
    return Book.objects.filter(published=True)


def for_update_query() -> Any:
    return Book.objects.select_for_update().order_by("pk").query


def for_update_of_query() -> Any:
    return Book.objects.select_for_update(of=("self",), nowait=True).order_by("pk").query


def filtered_books() -> Any:
    return Book.objects.filter(published=True, pages__gte=100)


def for_update_skip_locked_query() -> Any:
    return Book.objects.select_for_update(skip_locked=True).order_by("pk").query


def for_update_of_skip_locked_query() -> Any:
    return Book.objects.select_for_update(of=("self",), skip_locked=True).order_by("pk").query


def for_update_sliced_query() -> Any:
    return Book.objects.select_for_update().order_by("pk")[:3].query


def for_update_of_related_query() -> Any:
    return Book.objects.select_related("author").select_for_update(of=("self", "author")).query

"""Synchronous runners for the sans-I/O cores (ADR-0007 Validation, ADR-0011 Validation).

`run_core_sync` answers `Compile` with Django's own compiler and `Execute` with a cursor of
Django's real connection, `Evaluate` with Django's own evaluation (`list(queryset)`, as
`prefetch_one_level` does) and `BatchSize` with `connections[alias].ops.bulk_batch_size`, so the
same core can run beside the async runners and beside Django's own `Query.get_count` /
`has_results` / `get_aggregation` / `prefetch_related_objects`. `run_control_sync` serves the six
transaction-control requests of the `async_atomic` cores (`transaction.core`) on the same
connection, so those cores can run beside Django's own `transaction.atomic`. Tests only: they use
Django's sync connection, which `src/` never does.
"""

from __future__ import annotations

from typing import Any

from django.core.exceptions import EmptyResultSet
from django.db import connections

from asyncopation._django import aggregation
from asyncopation.engine.compiled import CompiledQuery, ResultKind
from asyncopation.engine.runner import BatchSize, Compile, Convert, Core, Evaluate
from asyncopation.transaction.core import (
    ControlCore,
    _Begin,
    _Commit,
    _Rollback,
    _SavepointCreate,
    _SavepointRelease,
    _SavepointRollback,
)


def _compile(request: Compile, alias: str) -> CompiledQuery:
    compiler = request.query.get_compiler(using=alias, elide_empty=request.elide_empty)
    try:
        sql, params = compiler.as_sql()
        if not sql:
            raise EmptyResultSet
    except EmptyResultSet:
        return CompiledQuery(alias, compiler, "", (), ResultKind.EMPTY, 0, False)
    return CompiledQuery(
        alias,
        compiler,
        sql,
        tuple(params),
        request.kind,
        compiler.col_count,
        bool(getattr(compiler, "has_extra_select", False)),
    )


def _execute(compiled: CompiledQuery) -> Any:
    if compiled.kind is ResultKind.EMPTY:
        return None
    with connections[compiled.alias].cursor() as cursor:
        cursor.execute(compiled.sql, compiled.params)
        row = cursor.fetchone()
    return row[: compiled.col_count] if row else row


def _convert(request: Convert) -> Any:
    return aggregation.finish_aggregation(
        request.compiled.compiler, request.outer_query, request.row, request.empty_set_result
    )


def _serve(request: Any, alias: str) -> Any:
    if isinstance(request, Evaluate):
        return list(request.queryset)
    if isinstance(request, BatchSize):
        ops = connections[request.alias].ops
        return ops.bulk_batch_size(list(request.fields), list(range(request.count)))
    if isinstance(request, Compile):
        return _compile(request, alias)
    if isinstance(request, Convert):
        return _convert(request)
    return _execute(request.compiled)


def run_core_sync[T](core: Core[T], alias: str) -> T:
    """Drive `core` to completion on Django's sync connection; errors are thrown into the core.
    `alias` is the one `Compile` / `Execute` use; `Evaluate` and `BatchSize` name their own."""
    try:
        request = next(core)
        while True:
            try:
                answer = _serve(request, alias)
            except Exception as exc:
                request = core.throw(exc)
            else:
                request = core.send(answer)
    except StopIteration as stop:
        return stop.value


# -- transaction control (ADR-0011) ------------------------------------------------------------
def _savepoint_sql(connection: Any, request: Any) -> str:
    ops = connection.ops
    if isinstance(request, _SavepointCreate):
        return ops.savepoint_create_sql(request.sid)
    if isinstance(request, _SavepointRelease):
        return ops.savepoint_commit_sql(request.sid)
    return ops.savepoint_rollback_sql(request.sid)


def _serve_control(request: Any, alias: str) -> None:
    """One control request on Django's connection, the way `PinnedExecutor` serves it on a pinned
    one: `_Begin` leaves autocommit, `_Commit` / `_Rollback` end the transaction and return to
    autocommit, the savepoint requests run the backend's own savepoint SQL with our sid."""
    connection = connections[alias]
    if isinstance(request, _Begin):
        connection.set_autocommit(False)
    elif isinstance(request, _Commit):
        try:
            connection.commit()
        finally:
            connection.set_autocommit(True)
    elif isinstance(request, _Rollback):
        try:
            connection.rollback()
        finally:
            connection.set_autocommit(True)
    elif isinstance(request, (_SavepointCreate, _SavepointRelease, _SavepointRollback)):
        with connection.cursor() as cursor:
            cursor.execute(_savepoint_sql(connection, request))
    else:  # pragma: no cover - a new request kind must be taught here
        raise TypeError(f"unknown control request {request!r}")


def run_control_sync[T](core: ControlCore[T], alias: str) -> T:
    """Drive an `async_atomic` enter / exit core to completion on Django's sync connection; an
    `Exception` raised while serving a request is thrown into the core (the drive loop's
    contract, ADR-0011 Decision 3)."""
    try:
        request = next(core)
        while True:
            try:
                _serve_control(request, alias)
            except Exception as exc:
                request = core.throw(exc)
            else:
                request = core.send(None)
    except StopIteration as stop:
        return stop.value

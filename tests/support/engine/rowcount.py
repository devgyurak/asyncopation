"""The ROWCOUNT shape of the compile and execute stages (ADR-0002 Decision 2, amended for #22) over
a compile-only wrapper and the gated recording driver of ``compile_env`` (no database)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from asyncopation.connection import lifecycle
from asyncopation.connection.executor import current_executor
from asyncopation.engine.compiled import CompiledQuery, ResultKind, compile_statement
from tests.support.compile_wrappers import make_wrapper
from tests.support.engine.evaluate import ALIAS, CompileEnv
from tests.support.engine.writes import (
    bare_update_query,
    books_over,
    delete_query,
    no_books,
    update_query,
)
from tests.support.hooks.events import Recorder, hooks

WRITE_QUERIES: dict[str, Callable[[str], Any]] = {
    "delete": lambda alias: delete_query(books_over(alias)),
    "update": lambda alias: update_query(books_over(alias), {"pages": 5}),
}
EMPTY_WRITE_QUERIES: dict[str, Callable[[str], Any]] = {
    "delete-of-nothing": lambda alias: delete_query(no_books(alias)),
    "update-without-values": lambda alias: bare_update_query(),
}


def compile_rowcount(name: str, alias: str) -> CompiledQuery:
    """``compile_statement(<case>, kind=ROWCOUNT)`` on the PostgreSQL compile-only wrapper."""
    query = {**WRITE_QUERIES, **EMPTY_WRITE_QUERIES}[name](alias)
    return compile_statement(
        query, alias, make_wrapper(alias), autocommit=True, kind=ResultKind.ROWCOUNT
    )


def fields_of(compiled: CompiledQuery) -> tuple[Any, ...]:
    """``(kind, requested, col_count, has_extra_select, values_names)``."""
    return (
        compiled.kind,
        compiled.requested,
        compiled.col_count,
        compiled.has_extra_select,
        compiled.values_names,
    )


@dataclass(frozen=True)
class RowcountExecuted:
    compiled: CompiledQuery
    result: Any
    statements: list[tuple[str, str | None, Any]]
    """``(kind, sql, params)`` of every call the driver received."""
    events: list[str]
    """The ADR-0005 events an observer saw."""


async def execute_rowcount_case(env: CompileEnv, name: str, *queued: Any) -> RowcountExecuted:
    """Compile the case for ``default`` and run ``execute_rowcount`` on its current executor, with
    ``queued`` driver results, under an observer."""
    from asyncopation.engine.execute import execute_rowcount

    env.default.queue(*queued)
    compiled = compile_rowcount(name, ALIAS)
    await lifecycle.ensure_driver(ALIAS)
    recorder = Recorder()
    with hooks().observe(recorder):
        result = await execute_rowcount(compiled, current_executor(ALIAS))
    statements = [
        (statement.kind, statement.sql, statement.params) for statement in env.default.statements
    ]
    return RowcountExecuted(compiled, result, statements, recorder.names)

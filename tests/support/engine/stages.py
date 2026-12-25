"""Runners for the engine stages without a database: compile, execute, materialize, and the
reference (Django's own iterable fed the same fixed rows). Control flow lives here."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from unittest import mock

from django.db.models.sql.compiler import SQLCompiler

from asyncopation.compile.scope import compile_scope
from asyncopation.engine.compiled import CompiledQuery, compile_query
from asyncopation.engine.execute import execute_multi
from asyncopation.engine.materialize import materialize
from tests.support.compile_wrappers import make_wrapper
from tests.support.engine.catalog import QUERYSETS, ROWS
from tests.support.snapshot import Snapshot, snapshot_result


def compile_case(name: str, alias: str, *, autocommit: bool = True) -> CompiledQuery:
    return compile_query(
        QUERYSETS[name](alias), make_wrapper(alias), alias=alias, autocommit=autocommit
    )


@dataclass(frozen=True)
class Recompiled:
    first: CompiledQuery
    second: CompiledQuery
    selected_before: Any
    selected_after: Any
    annotations_before: list[str]
    annotations_after: list[str]


def compile_case_twice(name: str, alias: str) -> Recompiled:
    """Compile ONE QuerySet twice (what two overlapping `alist()` calls on a wrapper do) and note
    whether the QuerySet's own Query changed."""
    queryset = QUERYSETS[name](alias)
    query = queryset.query
    selected_before = dict(getattr(query, "selected", None) or {})
    annotations_before = list(query.annotations)
    wrapper = make_wrapper(alias)
    first = compile_query(queryset, wrapper, alias=alias, autocommit=True)
    second = compile_query(queryset, wrapper, alias=alias, autocommit=True)
    return Recompiled(
        first,
        second,
        selected_before,
        dict(getattr(query, "selected", None) or {}),
        annotations_before,
        list(query.annotations),
    )


def materialized(name: str, alias: str) -> list[Any]:
    """What `materialize` builds from the case's fixed rows."""
    return materialized_rows(QUERYSETS[name](alias), ROWS[name], alias)


def materialized_rows(queryset: Any, rows: list[tuple[Any, ...]], alias: str) -> list[Any]:
    compiled = compile_query(queryset, make_wrapper(alias), alias=alias, autocommit=True)
    assert all(len(row) == compiled.col_count for row in rows), "fixed rows do not fit the SELECT"
    return materialize(queryset, compiled, rows)


def django_materialized(name: str, alias: str) -> list[Any]:
    """What Django's own iterable builds from the same rows: `execute_sql` returns them (after the
    `as_sql` it would run), everything after that is Django's code."""
    return django_materialized_rows(QUERYSETS[name](alias), ROWS[name], alias)


def django_materialized_rows(queryset: Any, rows: list[tuple[Any, ...]], alias: str) -> list[Any]:
    def execute_sql(self: SQLCompiler, *args: Any, **kwargs: Any) -> list[Any]:
        self.as_sql()
        return [rows]

    with (
        compile_scope(alias, make_wrapper(alias), autocommit=True),
        mock.patch.object(SQLCompiler, "execute_sql", execute_sql),
    ):
        return list(queryset)


def snapshots(name: str, alias: str) -> tuple[Snapshot, Snapshot]:
    """(ours, Django's) comparable snapshots of the case."""
    return (
        snapshot_result(materialized(name, alias)),
        snapshot_result(django_materialized(name, alias)),
    )


def param_values(compiled: CompiledQuery) -> tuple[Any, ...]:
    """The compiled params with the driver's adapter wrappers (psycopg `Int4`...) unwrapped."""
    return tuple(getattr(param, "obj", param) for param in compiled.params)


def attribute_values(result: list[Any], attribute: str) -> list[Any]:
    return [getattr(obj, attribute) for obj in result]


def cached_related(result: list[Any], name: str) -> list[Any]:
    """The related object cached on each instance under `name` (None when nothing is cached)."""
    return [obj._state.fields_cache.get(name) for obj in result]


def cached_flags(result: list[Any], name: str) -> list[bool]:
    """Whether each instance has `name` in its relation cache (loaded, maybe as None)."""
    return [name in obj._state.fields_cache for obj in result]


def none_flags(values: list[Any]) -> list[bool]:
    return [value is None for value in values]


def same_object_flags(values: list[Any], expected: Any) -> list[bool]:
    return [value is expected for value in values]


def peer_shape(result: list[Any]) -> tuple[int, int, bool]:
    """(distinct peer lists, length of the first, whether it holds exactly these instances)."""
    lists = [getattr(obj._state, "peers", None) for obj in result]
    first = lists[0] or []
    return (
        len({id(peers) for peers in lists}),
        len(first),
        [ref() for ref in first] == result,
    )


def fetch_mode_names(result: list[Any], *path: str) -> list[str]:
    """The class name of the fetch mode of each instance, or of the object cached along `path`
    (`select_related` names, one per level) on each instance."""
    return [type(_cached_along(obj, path)._state.fetch_mode).__name__ for obj in result]


def related_objects(result: list[Any], *path: str) -> list[Any]:
    """The object cached along `path` (`select_related` names) on each instance."""
    return [_cached_along(obj, path) for obj in result]


def _cached_along(obj: Any, path: tuple[str, ...]) -> Any:
    for name in path:
        obj = obj._state.fields_cache[name]
    return obj


def access_error(result: list[Any], attribute: str) -> str:
    """Class name of the error that reading `attribute` of the first instance raises, or "none"."""
    return blocked_access(result, attribute)[0]


def installs_ported_populate(name: str, alias: str) -> bool:
    """Whether the first `select_related` populator of case `name` gets the ported `populate`
    (set on the instance, shadowing Django's method)."""
    from asyncopation._django import query as dq

    compiled = compile_case(name, alias)
    queryset = QUERYSETS[name](alias)
    (populator, *_) = dq.related_populators(
        dq.klass_info(compiled.compiler),
        dq.select(compiled.compiler),
        alias,
        dq.queryset_fetch_mode(queryset),
    )
    return "populate" in vars(populator)


def blocked_access(result: list[Any], attribute: str) -> tuple[str, tuple[str, ...]]:
    """(class name of the error that reading `attribute` of the first instance raises, its notes);
    ("none", ()) when nothing is raised."""
    try:
        getattr(result[0], attribute)
    except Exception as exc:
        return type(exc).__name__, tuple(getattr(exc, "__notes__", ()))
    return "none", ()


def materialize_error(build: Callable[[], Any]) -> tuple[str, str]:
    """(class name, message) of the error `build()` raises, or ("none", "")."""
    try:
        build()
    except Exception as exc:
        return type(exc).__name__, str(exc)
    return "none", ""


# What `weak_ref(None)` raises: Django adds a None from_db() result to the peers list.
WEAK_REF_NONE = ("TypeError", "cannot create weak reference to 'NoneType' object")


def as_sql_calls(name: str, alias: str) -> int:
    """How many times `compile_query` calls `SQLCompiler.as_sql`."""
    original = SQLCompiler.as_sql
    calls: list[None] = []

    def counting(self: SQLCompiler, *args: Any, **kwargs: Any) -> Any:
        calls.append(None)
        return original(self, *args, **kwargs)

    with mock.patch.object(SQLCompiler, "as_sql", counting):
        compile_case(name, alias)
    return len(calls)


class FakeExecutor:
    """Records `fetch_all` calls and returns the rows it was built with."""

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, Any]] = []

    async def fetch_all(self, sql: str, params: Any) -> list[tuple[Any, ...]]:
        self.calls.append((sql, params))
        return self.rows


@dataclass(frozen=True)
class Executed:
    compiled: CompiledQuery
    rows: list[tuple[Any, ...]]
    fetched: list[tuple[str, Any]]
    result: list[tuple[Any, ...]]


async def execute_case(name: str, alias: str, rows: list[tuple[Any, ...]]) -> Executed:
    compiled = compile_case(name, alias)
    executor = FakeExecutor(rows)
    result = await execute_multi(compiled, executor)  # ty: ignore[invalid-argument-type]
    return Executed(compiled, rows, executor.calls, result)

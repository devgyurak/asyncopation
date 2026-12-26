"""Oracle compile-only wrapper builders, and Django's real Oracle wrapper to compare them with (ADR-0024).

``oracledb`` installs without Oracle's client libraries, so Django's own wrapper can be built everywhere. It is
given the two facts it would ask a server for, and every way to reach one is closed.
"""

from __future__ import annotations

import contextlib
import inspect
from collections.abc import Callable, Generator
from dataclasses import replace
from typing import Any, cast
from unittest import mock

from django.db.backends.oracle.base import DatabaseWrapper
from django.db.backends.oracle.features import DatabaseFeatures
from django.db.backends.oracle.utils import BoundVar, Oracle_datetime  # ty: ignore[missing-module-member]
from django.db.models import Count, F, Value
from django.db.models.functions import Concat, Lower, Now
from django.db.models.sql import UpdateQuery

from asyncopation import Param, declare
from asyncopation.compile.oracle import OracleCompileWrapper, wrapper_for
from asyncopation.compile.scope import compile_scope
from asyncopation.compile.server_info import OracleServerInfo
from harness.catalog.models import Author, Book, FieldZoo
from tests.support import compile_cases as cases
from tests.support import compile_differential as common
from tests.support.compile_wrappers import PG_SETTINGS
from tests.support.declared import compiled_with
from tools.guards.archlint import Ledger

ORACLE_SETTINGS: dict[str, Any] = {**PG_SETTINGS, "ENGINE": "django.db.backends.oracle"}
SERVERS: dict[str, OracleServerInfo] = {
    "19": OracleServerInfo((19, 3, 0, 0, 0)),
    "19-likec": OracleServerInfo((19, 3, 0, 0, 0), uses_likec=True),
    "21": OracleServerInfo((21, 3, 0, 0, 0)),
    "23.3": OracleServerInfo((23, 3, 0, 0, 0)),
    "23.26": OracleServerInfo((23, 26, 4, 0, 0)),
}

# What the compile-only wrapper has from `oracle/base.py`: copied (the rows of the ledger), composed of Django's
# classes, or left out, because only a connection needs it.
COMPOSED = frozenset(
    {"Database", "client_class", "creation_class", "features_class", "introspection_class", "ops_class"}
)  # fmt: skip
NOT_PORTED = frozenset(
    {
        "SchemaEditorClass", "validation_class", "_connection_pools", "is_pool", "pool", "close_pool",
        "get_connection_params", "get_new_connection", "init_connection_state", "create_cursor", "_commit",
        "_savepoint_commit", "_set_autocommit", "check_constraints", "is_usable", "close_if_health_check_failed",
        "oracledb_version", "__init__",
    }
)  # fmt: skip
INJECTED = frozenset(
    {"oracle_version", "operators"}
)  # pattern_ops is no class attribute of Django's


def fresh_wrapper(info: OracleServerInfo, alias: str = "default") -> OracleCompileWrapper:
    """An unregistered wrapper with `info` injected."""
    wrapper = OracleCompileWrapper(dict(ORACLE_SETTINGS), alias)
    wrapper.apply_server_info(info)
    return wrapper


def registered(alias: str, server: str = "23.26", **settings: Any) -> OracleCompileWrapper:
    return wrapper_for(alias, {**ORACLE_SETTINGS, **settings}, SERVERS[server])


def info_with(server: str, **changes: Any) -> OracleServerInfo:
    return replace(SERVERS[server], **changes)


def real_wrapper(info: OracleServerInfo, alias: str = "real") -> Any:
    """Django's own wrapper as it is after ``init_connection_state()`` on such a server."""
    wrapper: Any = DatabaseWrapper(dict(ORACLE_SETTINGS), alias)
    wrapper.__dict__["oracle_version"] = info.version
    kind = "_likec" if info.uses_likec else "_standard"
    wrapper.__dict__["operators"] = getattr(wrapper, f"{kind}_operators")
    wrapper.pattern_ops = getattr(wrapper, f"{kind}_pattern_ops")
    return wrapper


def _refuse(*args: Any, **kwargs: Any) -> Any:
    raise RuntimeError("no connection while comparing wrappers")


@contextlib.contextmanager
def connecting_forbidden() -> Generator[None]:
    """No connect path of Django's real wrapper reaches a server while active."""
    with contextlib.ExitStack() as stack:
        for name in ("get_new_connection", "ensure_connection", "create_cursor", "connect"):
            stack.enter_context(mock.patch.object(DatabaseWrapper, name, _refuse))
        yield


# ------------------------------------------------------------------------------------------- attributes


def django_members() -> set[str]:
    return {n for n in vars(DatabaseWrapper) if n not in {"__module__", "__doc__", "__firstlineno__",
                                                          "__static_attributes__"}}  # fmt: skip


def ported_names() -> set[str]:
    """The rows of the ledger for ``DatabaseWrapper`` of ``oracle.base``."""
    return {
        name.removeprefix("DatabaseWrapper.")
        for module, name in Ledger.load().ported
        if module == DatabaseWrapper.__module__ and name.startswith("DatabaseWrapper.")
    }


def accounted_members() -> set[str]:
    return ported_names() | COMPOSED | NOT_PORTED


def _observe(read: Callable[[], Any]) -> tuple[Any, ...]:
    try:
        value = read()
    except Exception as exc:
        return ("raises", type(exc).__name__)
    return ("value", value.__name__ if inspect.isfunction(value) else value)


def attribute_diffs(info: OracleServerInfo) -> dict[str, Any]:
    """The ported attributes, and those set from the server, that differ from Django's."""
    with connecting_forbidden():
        real, ours = real_wrapper(info), fresh_wrapper(info)
        pairs = {
            name: (_observe(lambda n=name: getattr(real, n)), _observe(lambda n=name: getattr(ours, n)))
            for name in [*ported_names() - {"get_database_version"}, "pattern_ops"]
        }  # fmt: skip
        pairs["get_database_version()"] = (real.get_database_version(), ours.get_database_version())
        return {name: pair for name, pair in pairs.items() if _without_types(pair[0]) != _without_types(pair[1])}  # fmt: skip


def _without_types(outcome: Any) -> Any:
    """`data_types` with its one function by name."""
    if isinstance(outcome, tuple) and isinstance(outcome[-1], dict):
        return {k: v.__name__ if inspect.isfunction(v) else v for k, v in outcome[-1].items()}
    return outcome


def decimal_column_types() -> tuple[list[str], list[str]]:
    """The type of a decimal column, with and without its digits: Django's and ours."""
    given = [{"max_digits": 10, "decimal_places": 2}, {"max_digits": None, "decimal_places": None}]
    real = DatabaseWrapper.data_types["DecimalField"]
    ours = OracleCompileWrapper.data_types["DecimalField"]
    return [real(data) for data in given], [ours(data) for data in given]


def feature_names() -> list[str]:
    """Every feature but those only Django's own checks and tests read: they ask the server or the real wrapper."""
    return sorted(
        name
        for name in dir(DatabaseFeatures)
        if not name.startswith("__")
        and not inspect.isfunction(getattr(DatabaseFeatures, name, None))
        and name not in {"supports_collation_on_charfield", "django_test_skips", "test_collations"}
    )


def feature_outcomes(info: OracleServerInfo) -> tuple[dict[str, Any], dict[str, Any]]:
    with connecting_forbidden():
        real, ours = real_wrapper(info), fresh_wrapper(info)
        names = feature_names()
        return (
            {n: _observe(lambda n=n: getattr(real.features, n)) for n in names},
            {n: _observe(lambda n=n: getattr(ours.features, n)) for n in names},
        )


def unreadable(outcomes: dict[str, Any]) -> list[str]:
    """The features that raised, so that two errors do not pass as two equal values."""
    return [name for name, outcome in outcomes.items() if outcome[0] != "value"]


# --------------------------------------------------------------------------------------------------- SQL


def _update_returning() -> Any:
    query = cast(UpdateQuery, Book.objects.filter(pk=1).query.chain(UpdateQuery))
    query.add_update_values({"title": "t"})
    query.returning_fields = [Book._meta.get_field("title"), Book._meta.get_field("pages")]  # ty: ignore[missing-attribute]
    return query


def _many_keys(count: int) -> Callable[[], Any]:
    return lambda: Book.objects.filter(pk__in=range(count)).query


CASES: dict[str, Callable[[], Any]] = {
    **{
        name: getattr(cases, name)
        for name in (
            "title_contains_author_name", "title_icontains_author_name", "title_startswith_author_name",
            "title_endswith_author_name", "title_istartswith_author_name", "title_iendswith_author_name",
            "title_contains_literal_with_wildcards", "title_regex", "title_iregex", "title_iexact",
            "published_date_lookup", "published_trunc_date", "published_extract_year", "metadata_key_lookup",
            "metadata_nested_key_lookup", "cast_pages_to_char", "cast_pages_to_uuid", "subquery_filter",
            "exists_filter", "binary_filter", "binary_insert", "binary_update", "uuid_filter",
            "aware_datetime_filter", "decimal_filter", "duration_filter", "json_contains_filter",
            "json_has_key_filter", "json_contained_by_filter", "bulk_insert_ignore_conflicts",
            "bulk_insert_update_conflicts", "update_filtered_through_a_join",
        )
    },
    **{
        name: getattr(common, name)
        for name in (
            "for_update_query", "for_update_of_query", "for_update_skip_locked_query",
            "for_update_of_skip_locked_query", "for_update_sliced_query", "for_update_of_related_query",
        )
    },
    "ordered-slice": lambda: Book.objects.order_by("title")[5:10].query,
    "ordered-by-a-boolean": lambda: Book.objects.order_by(F("published").desc(nulls_last=True)).query,
    "distinct": lambda: Book.objects.distinct().query,
    "group-by": lambda: Author.objects.annotate(n=Count("books")).filter(n__gt=1).query,
    "union": lambda: common.union_books().query,
    "difference": lambda: Book.objects.filter(pk__lt=5).difference(Book.objects.filter(pk=1)).query,
    "boolean-filter": lambda: Book.objects.filter(published=True).query,
    "functions": lambda: Book.objects.annotate(
        text=Concat(Lower("title"), Value("-"), "author__name"), now=Now()
    ).query,
    "1000-keys": _many_keys(1000),
    "1001-keys": _many_keys(1001),
    "update-returning": _update_returning,
}  # fmt: skip


def _comparable(value: Any) -> Any:
    """Parameters by class and content: Django's variables for ``RETURNING`` compare by identity."""
    if isinstance(value, BoundVar):
        return ("BoundVar", value.types, value.db_type)
    if isinstance(value, Oracle_datetime):
        return ("Oracle_datetime", value.isoformat())
    if isinstance(value, list | tuple):
        return [_comparable(item) for item in value]
    return (type(value), value)


def _compiled(build: Callable[[], Any], wrapper: Any, *, returning: bool) -> tuple[Any, ...]:
    try:
        compiler = build().get_compiler(connection=wrapper)
        if returning and hasattr(compiler, "returning_fields"):
            compiler.returning_fields = [FieldZoo._meta.pk]
        return ("sql", _comparable(compiler.as_sql()))
    except Exception as exc:
        return ("raises", type(exc).__name__, str(exc))


def compile_pair(name: str, server: str, *, returning: bool = False) -> tuple[Any, Any]:
    """The statement of Django's wrapper and of ours, outside a transaction for ours alone: autocommit is off, as
    ``select_for_update()`` needs it."""
    info = SERVERS[server]
    with connecting_forbidden():
        real = real_wrapper(info)
        real.get_autocommit = lambda: False  # Django connects to answer
        theirs = _compiled(CASES[name], real, returning=returning)
        ours = fresh_wrapper(info)
        with compile_scope("default", ours, autocommit=False):
            return theirs, _compiled(CASES[name], ours, returning=returning)


def compiled_text(name: str, server: str) -> str:
    """The SQL of our wrapper."""
    return str(compile_pair(name, server)[1][1][0][1])


def filter_and_declared(
    build: Callable[[Callable[[str], Any]], Any], value: str
) -> tuple[Any, Any]:
    """What ``filter()`` compiles for ``value`` on Oracle, and a declared query with a ``Param`` in its place:
    the first evaluation and one after another value."""
    wrapper = fresh_wrapper(SERVERS["23.26"])
    with compile_scope("default", wrapper, autocommit=True):  # `filter()` reads the features itself
        sql, params = build(lambda _name: value).query.get_compiler(connection=wrapper).as_sql()
    first = compiled_with(wrapper, declare(build(Param)), {"value": value})
    later = compiled_with(wrapper, declare(build(Param)), {"value": "a"}, {"value": value})
    expected = (sql, tuple(params))
    return [expected, expected], [(c.sql, tuple(c.params)) for c in (first[0], later[1])]

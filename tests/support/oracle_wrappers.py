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

import oracledb
from django.db import models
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
from asyncopation.connection import lifecycle
from harness.catalog.models import Author, Book, FieldZoo
from tests.support import compile_cases as cases
from tests.support import compile_differential as common
from tests.support.compile_wrappers import PG_SETTINGS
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
# classes, or left out, because only a connection needs it (`__init__` applies the option `use_returning_into`,
# which ADR-0024 Decision 5 refuses).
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
# Left out as well, but not in Django 6.1. Django main, reviewed 2026-12-27: `is_cluster` asks the server, for the list
# of Django's own tests to skip.
LATER_NOT_PORTED = frozenset({"is_cluster"})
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
    """Django's own wrapper after its own ``init_connection_state()`` on a connection that answers as such a server."""
    wrapper: Any = DatabaseWrapper(dict(ORACLE_SETTINGS), alias)
    wrapper.connection = mock.MagicMock(version=".".join(map(str, info.version)))
    wrapper.connection.cursor.return_value.execute.side_effect = _server(info)
    wrapper.ensure_connection = lambda: None  # it is connected (pytest-django forbids to ask)
    wrapper.init_connection_state()
    wrapper.oracle_version  # noqa: B018 - asks the connection, once
    del wrapper.ensure_connection
    wrapper.connection = None
    wrapper.get_autocommit = lambda: False  # Django connects to answer
    return wrapper


def _server(info: OracleServerInfo) -> Callable[..., None]:
    """A server that knows the two statements Django sets a session up with and its test of ``LIKE``."""

    def execute(sql: str, *args: Any) -> None:
        if sql.startswith("ALTER SESSION SET NLS_"):
            return
        assert sql.startswith("SELECT 1 FROM DUAL WHERE DUMMY LIKE TRANSLATE("), sql
        if info.uses_likec:
            raise oracledb.DatabaseError("ORA-12704: character set mismatch")

    return execute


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
    return ported_names() | COMPOSED | NOT_PORTED | (LATER_NOT_PORTED & django_members())


def _observe(read: Callable[[], Any]) -> tuple[Any, ...]:
    try:
        value = read()
    except Exception as exc:
        return ("raises", type(exc).__name__)
    return ("value", value.__name__ if inspect.isfunction(value) else value)


def attribute_diffs(info: OracleServerInfo) -> dict[str, Any]:
    """The ported attributes, and those set from the server, that differ from Django's."""
    real, ours = real_wrapper(info), fresh_wrapper(info)
    with connecting_forbidden():
        names = [*ported_names() - {"get_database_version"}, "pattern_ops"]
        theirs, mine = [_attributes(wrapper, names) for wrapper in (real, ours)]
    assert unreadable(theirs) == []
    return {name: (theirs[name], mine[name]) for name in theirs if theirs[name] != mine[name]}


def _attributes(wrapper: Any, names: list[str]) -> dict[str, Any]:
    found = {n: _functions_by_name(_observe(lambda n=n: getattr(wrapper, n))) for n in names}
    return {**found, "get_database_version()": _observe(wrapper.get_database_version)}


def _functions_by_name(outcome: Any) -> Any:
    """`data_types` with its one function by name."""
    kind, value = outcome
    if isinstance(value, dict):
        return kind, {k: v.__name__ if inspect.isfunction(v) else v for k, v in value.items()}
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
    real = real_wrapper(info)
    with connecting_forbidden():
        ours = fresh_wrapper(info)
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


# What Oracle does not have: Django's message.
REFUSED = {
    "for_update_sliced_query": "LIMIT/OFFSET is not supported with select_for_update on this database backend.",
    "json_contained_by_filter": "contained_by lookup is not supported on this database backend.",
    "json_contains_filter": "contains lookup is not supported on this database backend.",
}
COMPILED = [name for name in CASES if name not in REFUSED]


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
    real = real_wrapper(info)
    with connecting_forbidden():
        theirs = _compiled(CASES[name], real, returning=returning)
        ours = fresh_wrapper(info)
        with compile_scope("default", ours, autocommit=False):
            return theirs, _compiled(CASES[name], ours, returning=returning)


def compiled_text(name: str, server: str) -> str:
    """The SQL of our wrapper."""
    return str(compile_pair(name, server)[1][1][0][1])


class Country(models.Model):
    code = models.CharField(max_length=2, primary_key=True)
    name = models.CharField(max_length=10)

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return self.code


class City(models.Model):
    """A key that is text: compared with an empty string, alone or with a use of its relation."""

    country = models.ForeignKey(Country, models.CASCADE, null=True, related_name="+")
    home = models.ForeignKey(Country, models.CASCADE, related_name="+")

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return str(self.pk)


class Hut(models.Model):
    """A relation over a column that is a field of its own."""

    country_code = models.CharField(max_length=2)
    country = models.ForeignObject(
        Country, models.DO_NOTHING, from_fields=["country_code"], to_fields=["code"], related_name="+", null=True
    )  # fmt: skip

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return self.country_code


class Zone(models.Model):
    country = models.OneToOneField(Country, models.CASCADE, null=True, related_name="+")

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return str(self.pk)


class Spot(models.Model):
    """Its key is the key of a relation of the row it refers to."""

    zone = models.ForeignKey(Zone, models.CASCADE, to_field="country", related_name="+")

    class Meta:
        app_label = "oracle_tests"

    def __str__(self) -> str:
        return str(self.pk)


type Values = dict[str, Any]
type Build = Callable[[Callable[[str], Any]], Any]


def filter_and_declared(
    build: Build, *values: Values, alias: str = "default", wrapper: Any = None
) -> tuple[list[Any], list[Any]]:
    """What ``filter()`` compiles for each of ``values`` on Oracle, and what one declared query with ``Param``s in
    their place does, evaluated in that order. Both are built where Django's checks see Oracle's features."""
    wrapper = wrapper or fresh_wrapper(SERVERS["23.26"], alias)
    with compile_scope(alias, wrapper, autocommit=True):
        expected = [
            build(given.__getitem__).query.get_compiler(connection=wrapper).as_sql()
            for given in values
        ]
        declared: Any = declare(build(Param))
    with mock.patch.object(lifecycle, "compile_wrapper", return_value=wrapper):
        found = [declared._all.compile(given, alias, autocommit=True) for given in values]
    return [(sql, tuple(params)) for sql, params in expected], [(c.sql, c.params) for c in found]


def on_another_alias(default: Any, other: Any, value: str) -> tuple[list[Any], list[Any]]:
    """`filter_and_declared` for the alias of the wrapper ``other`` while ``default`` is the default one."""
    with compile_scope("default", default, autocommit=True):
        return filter_and_declared(
            lambda v: Book.objects.filter(title=v("value")),
            {"value": value},
            alias=other.alias,
            wrapper=other,
        )

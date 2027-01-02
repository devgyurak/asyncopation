"""Django's own UPDATE path as the oracle of the update cores, without a database (review m7 of
#22).

``django_update`` runs Django's ``QuerySet.update`` (or ``SQLUpdateCompiler.execute_sql`` of a
query) inside ``compile_scope`` of a compile-only wrapper whose ``cursor()`` is replaced, for the
run, by a recording cursor: the pk ``SELECT`` that ``pre_sql_setup`` executes is answered by the
given rows, every other statement by the next given row count. ``ours`` drives the matching core
with ``drive_scripted`` on the same wrapper and the same answers, so the two statement lists
(SQL and params, in order) and results can be compared. Every function only observes and returns
an outcome; the tests assert.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from django.db.models import QuerySet, sql
from django.db.models.functions import Upper
from django.db.models.sql import constants

from asyncopation.compile.scope import compile_scope
from asyncopation.engine.write import update_core, update_queryset_core
from harness.catalog.models import Book
from tests.support.compile_wrappers import make_wrapper
from tests.support.engine.writes import drive_scripted, mysql_wrapper, pk_rows

ROW_COUNT: Any = constants.ROW_COUNT
WRAPPERS: dict[str, Callable[[str], Any]] = {"postgresql": make_wrapper, "mysql": mysql_wrapper}
ROWS = pk_rows([10, 11])
COUNTS = (2, 2, 2)


class _RecordingCursor:
    """What Django's compiler needs of a cursor: ``execute``, ``rowcount``, ``fetchmany``."""

    def __init__(self, log: list[tuple[str, tuple[Any, ...]]], counts: Iterator[int], empty: Any):
        self._log = log
        self._counts = counts
        self._empty = empty
        self._rows: list[Any] = []
        self.rowcount: int | None = None

    def execute(self, statement: str, params: Any = None) -> None:
        self._log.append((statement, tuple(params or ())))
        if _is_select(statement):
            self._rows = list(ROWS)
        else:
            self.rowcount = next(self._counts)

    def fetchmany(self, size: int) -> Any:
        rows, self._rows = self._rows, []
        return rows or self._empty

    def close(self) -> None:
        pass


@dataclass(frozen=True)
class Statements:
    executed: list[tuple[str, tuple[Any, ...]]]
    result: Any


def _django(alias: str, backend: str, run: Callable[[], Any]) -> Statements:
    wrapper = WRAPPERS[backend](alias)
    log: list[tuple[str, tuple[Any, ...]]] = []
    counts = iter(COUNTS)
    empty = wrapper.features.empty_fetchmany_value
    wrapper.cursor = lambda: _RecordingCursor(log, counts, empty)
    try:
        with compile_scope(alias, wrapper, autocommit=True):
            result = run()
    finally:
        del wrapper.cursor
    return Statements(log, result)


def _is_select(statement: str) -> bool:
    return statement.lstrip().upper().startswith("SELECT")


def _answers(by_django: Statements) -> list[Any]:
    """Our scripted answers for the statements Django executed, given as Django's cursor got them:
    ``ROWS`` for its SELECT, the next of ``COUNTS`` for each other statement."""
    counts = iter(COUNTS)
    return [ROWS if _is_select(sql_) else next(counts) for sql_, _params in by_django.executed]


# -- QuerySet.update -----------------------------------------------------------------------------
UPDATES: dict[str, Callable[[str], QuerySet[Any]]] = {
    "ordered-through-a-join": lambda alias: (
        Book.objects.using(alias).filter(author__name="author-1").order_by("title")
    ),
    "extra-ordered-through-a-join": lambda alias: (
        Book.objects.using(alias)
        .filter(author__name="author-1")
        .extra(select={"x": "1"}, order_by=["x"])
    ),
    "annotated-through-a-join": lambda alias: (
        Book.objects.using(alias).filter(author__name="author-1").annotate(n=Upper("author__name"))
    ),
}


@dataclass(frozen=True)
class Compared:
    django: Statements
    ours: Statements
    for_write: tuple[bool, bool]
    """``_for_write`` of the QuerySet after Django's ``update()`` and after our core."""


def compare_update(name: str, alias: str, backend: str, values: dict[str, Any]) -> Compared:
    """``UPDATES[name](alias).update(**values)`` by Django and by ``update_queryset_core``."""
    django_queryset = UPDATES[name](alias)
    django = _django(alias, backend, lambda: django_queryset.update(**values))
    queryset = UPDATES[name](alias)
    trace = drive_scripted(
        update_queryset_core(queryset, values, alias),
        alias,
        _answers(django),
        wrapper=WRAPPERS[backend](alias),
    )
    if trace.error is not None:
        raise trace.error
    return Compared(
        django,
        Statements(list(trace.executed), trace.result),
        (django_queryset._for_write, queryset._for_write),  # ty: ignore[missing-attribute] - missing from django-types
    )


# -- an UpdateQuery that keeps the QuerySet's select (Model.save's `_update()` builds one) -------
def underscore_update_query(alias: str) -> Any:
    """``QuerySet._update``'s query of a QuerySet with an ``extra(select=...)`` through a join:
    chained to an ``UpdateQuery`` with its update fields, the annotations dropped, but no
    ``clear_select_clause()`` (the extra select stays unmasked)."""
    queryset = Book.objects.using(alias).filter(author__name="author-1").extra(select={"x": "1"})
    query: Any = queryset.query.chain(sql.UpdateQuery)
    query.add_update_fields([(Book._meta.get_field("pages"), None, 5)])
    query.annotations = {}
    return query


def compare_compiler(alias: str, backend: str) -> Compared:
    """``SQLUpdateCompiler.execute_sql(ROW_COUNT)`` of ``underscore_update_query`` by Django and
    ``update_core`` of the same query."""
    django = _django(
        alias,
        backend,
        lambda: underscore_update_query(alias).get_compiler(alias).execute_sql(ROW_COUNT),
    )
    trace = drive_scripted(
        update_core(underscore_update_query(alias), alias),
        alias,
        _answers(django),
        wrapper=WRAPPERS[backend](alias),
    )
    if trace.error is not None:
        raise trace.error
    return Compared(django, Statements(list(trace.executed), trace.result), (False, False))

"""Drive the write cores of ``engine.write`` (ADR-0013 Decision 8) without a runner or a database.

``drive_scripted`` serves a core the way ``run_core`` does, minus the I/O: every synchronous
stretch of the core runs inside ``compile_scope`` on a compile-only wrapper (so a core that reads
``connections[alias].features`` sees the wrapper's server, and anything that tries a cursor fails
with ``CompileOnlyConnectionError``), ``Compile`` is answered by the real compile stage, ``Execute``
by the next scripted answer (an EMPTY statement takes none: ``[]`` for MULTI, ``None`` for SINGLE
and ROWCOUNT, as ``execute_multi`` / ``execute_single`` / ``execute_rowcount`` answer it),
``MarkForRollbackOnError`` / ``Atomic`` by driving their nested core the same way (its requests are
recorded in the same trace, after the wrapping request), and ``SendSignal`` by ``[]`` (or, with
``send_signals=True``, by ``Signal.send`` to the connected sync receivers, so a receiver that
connects or disconnects receivers changes what the core asks next, as under ``Signal.asend``). An
``Exception`` raised while serving is thrown into the core. Scripted answers left over when the core
returned are a broken script: ``drive_scripted`` raises ``UnusedAnswers`` (when the core raised,
they are only recorded in ``WriteTrace.unused``). ``tests/unit/engine/test_drive_scripted.py``
checks the driver against ``run_core`` over the recording driver.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from django.db.models import Count, F, QuerySet, sql
from django.test import override_settings

from asyncopation._django.update import update_alias
from asyncopation.compile.scope import compile_scope
from asyncopation.engine.compiled import CompiledQuery, ResultKind, compile_statement
from asyncopation.engine.runner import (
    Atomic,
    Compile,
    Execute,
    MarkForRollbackOnError,
    SendSignal,
)
from asyncopation.engine.write import update_core, update_queryset_core
from harness.catalog.models import Book, BookEdition, Category, Restaurant
from tests.support.compile_wrappers import make_wrapper
from tests.support.engine import routers
from tests.support.mysql_wrappers import VERSIONS, make_mysql_wrapper

CHUNK = 100
"""``GET_ITERATOR_CHUNK_SIZE``."""


class NoScriptedAnswer(LookupError):
    """An ``Execute`` arrived after the scripted answers ran out."""


class UnusedAnswers(AssertionError):
    """The core returned with scripted answers left over: the script does not fit the core."""


@dataclass
class WriteTrace:
    """What a write core asked for, what it was answered and how it ended."""

    requests: list[Any] = field(default_factory=list)
    compiled: list[CompiledQuery] = field(default_factory=list)
    result: Any = None
    error: BaseException | None = None
    unused: list[Any] = field(default_factory=list)
    """Scripted answers no ``Execute`` took (only when the core raised)."""

    @property
    def request_names(self) -> list[str]:
        return [type(request).__name__ for request in self.requests]

    @property
    def compile_kinds(self) -> list[ResultKind]:
        """The ``kind`` of every ``Compile`` request, in order."""
        return [request.kind for request in self.requests if isinstance(request, Compile)]

    @property
    def compiled_kinds(self) -> list[ResultKind]:
        """The ``kind`` of every ``CompiledQuery`` the compile stage answered (EMPTY included)."""
        return [compiled.kind for compiled in self.compiled]

    @property
    def statements(self) -> list[CompiledQuery]:
        """Every non-EMPTY statement the core executed, in order."""
        return [
            request.compiled
            for request in self.requests
            if isinstance(request, Execute) and request.compiled.kind is not ResultKind.EMPTY
        ]

    @property
    def sqls(self) -> list[str]:
        return [statement.sql for statement in self.statements]

    @property
    def params(self) -> list[tuple[Any, ...]]:
        """The params of every non-EMPTY statement, in order."""
        return [statement.params for statement in self.statements]

    @property
    def param_counts(self) -> list[int]:
        return [len(statement.params) for statement in self.statements]

    @property
    def executed(self) -> list[tuple[str, tuple[Any, ...]]]:
        """``(sql, params)`` of every non-EMPTY statement, as a driver receives them."""
        return [(statement.sql, statement.params) for statement in self.statements]

    @property
    def error_shape(self) -> tuple[str, str] | None:
        return None if self.error is None else (type(self.error).__name__, str(self.error))

    def statements_on(self, prefix: str) -> list[CompiledQuery]:
        """The executed statements whose SQL starts with ``prefix``."""
        return [statement for statement in self.statements if statement.sql.startswith(prefix)]


@dataclass(frozen=True)
class _Done:
    value: Any


def drive_scripted(
    core: Any,
    alias: str,
    answers: list[Any] | tuple[Any, ...] = (),
    *,
    wrapper: Any = None,
    send_signals: bool = False,
) -> WriteTrace:
    """Run ``core`` to its end (see the module docstring); the core's error is recorded, leftover
    answers of a core that returned raise ``UnusedAnswers``."""
    trace = WriteTrace()
    queue = list(answers)
    used = make_wrapper(alias) if wrapper is None else wrapper
    try:
        trace.result = _drive(core, alias, used, queue, trace, send_signals)
    except Exception as exc:
        trace.error = exc
        trace.unused = queue
        return trace
    if queue:
        raise UnusedAnswers(f"the core returned {trace.result!r} with answers left over: {queue}")
    return trace


def _drive(
    core: Any,
    alias: str,
    wrapper: Any,
    queue: list[Any],
    trace: WriteTrace,
    send_signals: bool = False,
) -> Any:
    def step(advance: Callable[..., Any], *args: Any) -> Any:
        with compile_scope(alias, wrapper, autocommit=True):
            try:
                return advance(*args)
            except StopIteration as stop:
                return _Done(stop.value)

    request = step(next, core)
    while not isinstance(request, _Done):
        trace.requests.append(request)
        try:
            answer = _serve(request, alias, wrapper, queue, trace, send_signals)
        except Exception as exc:
            request = step(core.throw, exc)
        else:
            request = step(core.send, answer)
    return request.value


def _serve(
    request: Any,
    alias: str,
    wrapper: Any,
    queue: list[Any],
    trace: WriteTrace,
    send_signals: bool = False,
) -> Any:
    if isinstance(request, Compile):
        compiled = compile_statement(
            request.query,
            alias,
            wrapper,
            autocommit=True,
            kind=request.kind,
            elide_empty=request.elide_empty,
        )
        trace.compiled.append(compiled)
        return compiled
    if isinstance(request, Execute):
        if request.compiled.kind is ResultKind.EMPTY:
            return [] if request.compiled.requested is ResultKind.MULTI else None
        if not queue:
            raise NoScriptedAnswer(f"no scripted answer for {request.compiled.sql}")
        return queue.pop(0)
    if isinstance(request, (MarkForRollbackOnError, Atomic)):
        return _drive(request.core, alias, wrapper, queue, trace, send_signals)
    if isinstance(request, SendSignal):
        if send_signals:
            return request.signal.send(request.sender, **request.named)
        return []
    raise TypeError(f"drive_scripted() serves no {type(request).__name__} request")


# -- wrappers -----------------------------------------------------------------------------------
def mysql_wrapper(alias: str) -> Any:
    """The MySQL 8.4 compile-only wrapper of ``alias`` (``update_can_self_select`` is False)."""
    return make_mysql_wrapper(alias, VERSIONS["mysql-8.4"])


def mariadb_wrapper(alias: str) -> Any:
    """The MariaDB 11.8 compile-only wrapper of ``alias`` (``update_can_self_select`` is True)."""
    return make_mysql_wrapper(alias, VERSIONS["mariadb-11.8"])


# -- querysets and queries ------------------------------------------------------------------------
def books_over(alias: str, pages: int = 100) -> QuerySet[Book]:
    return Book.objects.using(alias).filter(pages__gt=pages)


def no_books(alias: str) -> QuerySet[Book]:
    return Book.objects.using(alias).filter(pk__in=[])


def books_by_author_name(alias: str) -> QuerySet[Book]:
    """A filter through a join: an UPDATE of it spans two tables."""
    return Book.objects.using(alias).filter(author__name="author-1")


def restaurants(alias: str) -> QuerySet[Restaurant]:
    return Restaurant.objects.using(alias).filter(seats__gte=0)


def no_restaurants(alias: str) -> QuerySet[Restaurant]:
    """An MTI QuerySet that matches nothing (``pk__in=[]``): the pk SELECT is EMPTY."""
    return Restaurant.objects.using(alias).filter(pk__in=[])


def editions_by_author_name(alias: str) -> QuerySet[BookEdition]:
    """A join over a model with a composite primary key ``(book, number)``."""
    return BookEdition.objects.using(alias).filter(book__author__name="author-1")


def leaf_categories(alias: str) -> QuerySet[Category]:
    """A self-referencing subquery (``delete_can_self_reference_subquery`` on MySQL / MariaDB)."""
    leaves = Category.objects.using(alias).filter(children__isnull=True)
    return Category.objects.using(alias).filter(pk__in=leaves)


def update_query(queryset: QuerySet[Any], values: dict[str, Any]) -> Any:
    """The ``UpdateQuery`` ``QuerySet.update(**values)`` prepares (chain, values, no SELECT)."""
    query: Any = queryset.query.chain(sql.UpdateQuery)
    query.add_update_values(values)
    query.clear_select_clause()
    return query


def bare_update_query() -> Any:
    """An ``UpdateQuery`` without values: its SQL is empty (EMPTY)."""
    return sql.UpdateQuery(Book)


def delete_query(queryset: QuerySet[Any]) -> Any:
    """``QuerySet._raw_delete``'s query: a clone turned into a ``DeleteQuery``."""
    query = queryset.query.clone()
    query.__class__ = sql.DeleteQuery
    return query


def query_shape(query: Any) -> tuple[Any, ...]:
    """What ``pre_sql_setup`` changes on a query: where clause, related ids, refcounts, values."""
    return (
        len(query.where.children),
        getattr(query, "related_ids", None),
        dict(query.alias_refcount),
        len(getattr(query, "values", ())),
        dict(getattr(query, "related_updates", {})),
    )


def pks(count: int, start: int = 1) -> list[int]:
    return list(range(start, start + count))


def pk_rows(values: list[int]) -> list[tuple[int]]:
    """The rows of a pk ``SELECT`` (one column)."""
    return [(value,) for value in values]


def chunked_answers(total: int, per_chunk: Callable[[list[int]], list[Any]]) -> list[Any]:
    """Scripted answers for ``total`` pks cut in ``GET_ITERATOR_CHUNK_SIZE`` chunks."""
    values = pks(total)
    answers: list[Any] = []
    for offset in range(0, total, CHUNK):
        answers.extend(per_chunk(values[offset : offset + CHUNK]))
    return answers


def delete_counts(chunk: list[int]) -> list[Any]:
    """One DELETE per chunk, answered by the chunk's size."""
    return [len(chunk)]


def related_update_answers(chunk: list[int]) -> list[Any]:
    """A chunk of an MTI related update: the pk SELECT's rows, then the ancestor UPDATE's count
    (the child's own UPDATE has no values: EMPTY, no answer taken)."""
    return [pk_rows(chunk), len(chunk)]


# -- QuerySet.update()'s checks, beside Django's own -------------------------------------------
REFUSED_UPDATES: dict[str, Callable[[str], QuerySet[Any]]] = {
    "combined": lambda alias: Book.objects.using(alias).union(Book.objects.using(alias)),
    "sliced": lambda alias: Book.objects.using(alias).all()[:3],
    "distinct-fields": lambda alias: Book.objects.using(alias).distinct("title"),
    "ordered-by-an-aggregate": lambda alias: (
        Book.objects.using(alias).annotate(n=Count("orders")).order_by("n")
    ),
}
"""QuerySets ``update()`` refuses before any I/O (Django raises before touching a connection)."""


def django_update_error(name: str, alias: str, values: dict[str, Any]) -> tuple[str, str] | None:
    """The ``(type, message)`` Django's ``QuerySet.update`` raises for ``REFUSED_UPDATES[name]``."""
    try:
        REFUSED_UPDATES[name](alias).update(**values)
    except Exception as exc:
        return type(exc).__name__, str(exc)
    return None


def core_update_trace(name: str, alias: str, values: dict[str, Any]) -> WriteTrace:
    """``update_queryset_core`` over ``REFUSED_UPDATES[name]``."""
    return drive_scripted(update_queryset_core(REFUSED_UPDATES[name](alias), values, alias), alias)


def ordered_by_annotation(alias: str) -> QuerySet[Book]:
    """A QuerySet ordered by a (non-aggregate) annotation: ``update()`` inlines it."""
    return Book.objects.using(alias).annotate(p=F("pages")).order_by("-p")


def evaluated_books(alias: str) -> QuerySet[Book]:
    """A QuerySet whose result cache is filled (as if evaluated), without I/O."""
    queryset = Book.objects.using(alias).all()
    queryset._result_cache = []
    return queryset


# -- the alias of an update (the write router) --------------------------------------------------
@dataclass(frozen=True)
class RoutedUpdate:
    alias: str
    for_write: bool
    read_alias: str
    """What the QuerySet's ``db`` answered before (the read router)."""


def routed_update_alias() -> RoutedUpdate:
    """``update_alias`` of ``Book.objects.all()`` under a router whose read and write answers
    differ."""
    with override_settings(DATABASE_ROUTERS=[routers.SPLIT_PATH]):
        queryset = Book.objects.all()
        read_alias = queryset.db
        alias = update_alias(queryset)
        return RoutedUpdate(alias, queryset._for_write, read_alias)  # ty: ignore[missing-attribute] - missing from django-types


def update_alias_error_of_a_sliced_queryset() -> BaseException:
    """The error of ``update_alias`` on a sliced QuerySet under a router whose ``db_for_write``
    raises (so a router asked before the checks would show)."""
    with override_settings(DATABASE_ROUTERS=[routers.RAISING_WRITE_PATH]):
        try:
            update_alias(Book.objects.all()[:3])
        except BaseException as error:
            return error
    raise AssertionError("update_alias accepted a sliced QuerySet")


def mysql_join_update_trace(alias: str) -> WriteTrace:
    """``update_core`` of a joined update on the MySQL wrapper: the pk pre-select answers 10 and
    11, the UPDATE 2 rows."""
    query = update_query(books_by_author_name(alias), {"pages": 5})
    return drive_scripted(
        update_core(query, alias), alias, [pk_rows([10, 11]), 2], wrapper=mysql_wrapper(alias)
    )

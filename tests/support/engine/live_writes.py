"""The write cores of ``engine.write`` (ADR-0013 Decision 8) on the live test database, beside
Django's own sync equivalents (``QuerySet._raw_delete``, ``QuerySet.update``,
``UpdateQuery.update_batch``, ``DeleteQuery.delete_batch``) on the same seeded data.

Django's side runs first, in a worker thread, inside ``transaction.atomic()`` that is rolled back
once the count and the rows were read, so the committed seed is untouched for our side; our side
then runs through ``run_core`` (in autocommit or inside ``async_atomic``) and its rows are read
back through the sync ORM. ``writable_db`` re-seeds after the test. Results are compared with their
type; rows as ``values_list()`` tuples in pk order. Every function only observes and returns an
outcome; the tests assert.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from django.db import IntegrityError, connections, transaction
from django.db.models import F, Model, QuerySet, sql
from django.dispatch import Signal

from asyncopation.connection import lifecycle
from asyncopation.engine.compiled import ResultKind
from asyncopation.engine.cores import count_core
from asyncopation.engine.runner import (
    Atomic,
    Compile,
    Core,
    Execute,
    MarkForRollbackOnError,
    SendSignal,
    run_core,
)
from asyncopation.engine.write import (
    delete_batch_core,
    raw_delete_core,
    update_batch_core,
    update_core,
    update_queryset_core,
)
from asyncopation.transaction import async_atomic
from harness.catalog.models import Book, BookEdition, Category, Comment, Place, Restaurant
from harness.settings import VENDOR
from tests.support.engine.write_runs import block_state
from tests.support.engine.writes import delete_query, update_query
from tests.support.executors.ops import raised_by
from tests.support.seeded import in_sync
from tests.support.sync_runner import run_core_sync

ALIAS = "default"
FAKE_PK_BASE = 10**6
"""Pks no seeded row has: they push a batch over a ``GET_ITERATOR_CHUNK_SIZE`` boundary."""


class Rollback(Exception):
    """Raised to roll a block back on purpose."""


# -- cases ---------------------------------------------------------------------------------------
RAW_DELETES: dict[str, Callable[[], QuerySet[Any]]] = {
    "filtered": lambda: Comment.objects.filter(body__startswith="on book-1"),
    "through-a-join": lambda: Comment.objects.filter(content_type__model="book"),
    "self-referencing-subquery": lambda: Category.objects.filter(
        pk__in=Category.objects.filter(children__isnull=True)
    ),
    "no-match": lambda: Comment.objects.filter(body="nothing"),
    "empty": lambda: Comment.objects.filter(pk__in=[]),
}
"""``QuerySet._raw_delete`` cases. Nothing references a comment or a leaf category, so no FK
constraint (deferred on PostgreSQL) fails at COMMIT."""

UPDATES: dict[str, tuple[Callable[[], QuerySet[Any]], Callable[[], dict[str, Any]]]] = {
    "filtered": (lambda: Book.objects.filter(pages__gt=200), lambda: {"pages": 7}),
    "expression": (lambda: Book.objects.filter(pages__lt=150), lambda: {"pages": F("pages") + 1}),
    "through-a-join": (
        lambda: Book.objects.filter(author__name__startswith="author-1"),
        lambda: {"pages": 3},
    ),
    "unchanged-values": (lambda: Book.objects.all(), lambda: {"pages": F("pages")}),
    "same-value-twice": (lambda: Place.objects.all(), lambda: {"name": "place-0"}),
    "mti-ancestor-field": (lambda: Restaurant.objects.all(), lambda: {"name": "renamed"}),
    "mti-both-tables": (
        lambda: Restaurant.objects.filter(seats__isnull=False),
        lambda: {"name": "renamed", "seats": 9},
    ),
    "mti-empty": (lambda: Restaurant.objects.filter(pk__in=[]), lambda: {"name": "renamed"}),
    "mti-no-match": (
        lambda: Restaurant.objects.filter(seats__gt=10**6),
        lambda: {"name": "renamed", "seats": 9},
    ),
    "composite-pk-through-a-join": (
        lambda: BookEdition.objects.filter(book__author__name__startswith="author-1"),
        lambda: {"released": None, "isbn": F("isbn")},
    ),
    "ordered-by-an-annotation": (
        lambda: Book.objects.annotate(p=F("pages")).order_by("-p").filter(pages__gt=300),
        lambda: {"pages": 1},
    ),
    "no-match": (lambda: Book.objects.filter(pages__lt=0), lambda: {"pages": 1}),
    "empty": (lambda: Book.objects.filter(pk__in=[]), lambda: {"pages": 1}),
}
"""``QuerySet.update`` cases: rows that already hold the value count as matched (Django's MySQL
backend connects with ``FOUND_ROWS``); a join takes MySQL's pk pre-select path and PostgreSQL's
subquery path; an MTI update of a parent field runs an ancestor UPDATE."""

UPDATE_BATCHES: dict[str, tuple[type[Model], Callable[[], dict[str, Any]]]] = {
    "one-table": (Book, lambda: {"pages": 11}),
    "mti-ancestor-field": (Restaurant, lambda: {"name": "batched"}),
    "composite-pk": (BookEdition, lambda: {"released": None}),
}
DELETE_BATCHES: dict[str, type[Model]] = {
    "comments": Comment,
    "leaf-categories": Category,
    "composite-pk": BookEdition,
}

TABLES: tuple[type[Model], ...] = (Book, BookEdition, Comment, Category, Place, Restaurant)


def table_rows() -> dict[str, list[tuple[Any, ...]]]:
    """Every row of the tables the cases touch, in pk order (sync ORM)."""
    return {
        model._meta.label: list(cast(Any, model)._base_manager.order_by("pk").values_list())
        for model in TABLES
    }


def typed(value: Any) -> tuple[str, Any]:
    return type(value).__name__, value


def _pks(model: type[Model]) -> list[Any]:
    """The model's pks, plus fake ones past a chunk boundary (``delete_batch`` of categories keeps
    only the leaves: nothing may reference a deleted row)."""
    queryset = cast(Any, model)._base_manager.order_by("pk")
    if model is Category:
        queryset = queryset.filter(children__isnull=True)
    real = list(queryset.values_list("pk", flat=True))
    if model is BookEdition:  # composite pks: `(book_id, number)` tuples
        return real + [(FAKE_PK_BASE + offset, 1) for offset in range(60)]
    return real + list(range(FAKE_PK_BASE, FAKE_PK_BASE + 60))


# -- one side each --------------------------------------------------------------------------------
@dataclass(frozen=True)
class Side:
    result: tuple[str, Any]
    rows: dict[str, list[tuple[Any, ...]]]


@dataclass(frozen=True)
class Pair:
    django: Side
    ours: Side
    seed: dict[str, list[tuple[Any, ...]]]

    @property
    def changed(self) -> bool:
        """The case changed something (guards against a vacuous comparison)."""
        return self.django.rows != self.seed


def _django_side(run: Callable[[], Any]) -> Side:
    """Run Django's sync operation inside a block that is rolled back after reading."""
    with transaction.atomic(using=ALIAS):
        result = run()
        side = Side(typed(result), table_rows())
        transaction.set_rollback(True, using=ALIAS)
    return side


def _sync_operation(kind: str, name: str, pk_list: list[Any]) -> Callable[[], Any]:
    if kind == "raw-delete":
        return lambda: RAW_DELETES[name]()._raw_delete(ALIAS)
    if kind == "update":
        build, values = UPDATES[name]
        return lambda: build().update(**values())
    if kind == "update-batch":
        model, values = UPDATE_BATCHES[name]
        return lambda: sql.UpdateQuery(model).update_batch(pk_list, values(), ALIAS)
    model = DELETE_BATCHES[name]
    return lambda: sql.DeleteQuery(model).delete_batch(pk_list, ALIAS)


def _core(kind: str, name: str, pk_list: list[Any]) -> Core[Any]:

    if kind == "raw-delete":
        return raw_delete_core(RAW_DELETES[name]())
    if kind == "update":
        build, values = UPDATES[name]
        queryset = build()
        return update_queryset_core(queryset, values(), queryset.db)
    if kind == "update-batch":
        model, values = UPDATE_BATCHES[name]
        return update_batch_core(model, pk_list, values(), ALIAS)
    return delete_batch_core(DELETE_BATCHES[name], pk_list)


def _batch_pks(kind: str, name: str) -> list[Any]:
    if kind == "update-batch":
        return _pks(UPDATE_BATCHES[name][0])
    if kind == "delete-batch":
        return _pks(DELETE_BATCHES[name])
    return []


async def compare(kind: str, name: str, mode: str = "autocommit") -> Pair:
    """Django's sync operation and our core on the same seed; ``mode`` is ``autocommit`` or
    ``atomic`` (our side inside ``async_atomic``, committed)."""
    seed = await in_sync(table_rows)
    pk_list = await in_sync(lambda: _batch_pks(kind, name))
    django = await in_sync(lambda: _django_side(_sync_operation(kind, name, pk_list)))
    if mode == "atomic":
        async with async_atomic(ALIAS):
            result = await run_core(_core(kind, name, pk_list), ALIAS)
    else:
        result = await run_core(_core(kind, name, pk_list), ALIAS)
    ours = Side(typed(result), await in_sync(table_rows))
    return Pair(django, ours, seed)


@dataclass(frozen=True)
class RolledBack:
    result: tuple[str, Any] | None
    django: Side
    """Django's operation on the same seed (rolled back too)."""
    rows_before: dict[str, list[tuple[Any, ...]]]
    rows_after: dict[str, list[tuple[Any, ...]]]
    error: str | None

    @property
    def wrote(self) -> bool:
        """The operation changes rows (Django's side saw them changed before its rollback)."""
        return self.django.rows != self.rows_before


async def rolled_back(kind: str, name: str) -> RolledBack:
    """Our core inside an ``async_atomic`` block that is then rolled back, beside Django's
    operation (rolled back too)."""
    before = await in_sync(table_rows)
    pk_list = await in_sync(lambda: _batch_pks(kind, name))
    django = await in_sync(lambda: _django_side(_sync_operation(kind, name, pk_list)))
    result: tuple[str, Any] | None = None
    error: str | None = None
    try:
        async with async_atomic(ALIAS):
            result = typed(await run_core(_core(kind, name, pk_list), ALIAS))
            raise Rollback
    except Rollback:
        pass
    except Exception as exc:
        error = type(exc).__name__
    return RolledBack(result, django, before, await in_sync(table_rows), error)


# -- the rollback mark ---------------------------------------------------------------------------
FAILING_UPDATE = {"pages": -1} if VENDOR == "oracle" else {"title": None}
"""The UPDATE raises ``IntegrityError`` at once: ``Book.title`` is NOT NULL. On Oracle it is not, and NULL in a number column
is a plain ``DatabaseError`` of the driver, so there it is the CHECK of ``Book.pages``."""

SHAPES = ("direct", "nested-no-savepoint", "nested-savepoint")
"""Where the failing ``update()`` runs inside the outer block: in it, in a nested
``savepoint=False`` block, in a nested savepoint block."""


@dataclass(frozen=True)
class MarkSide:
    caught: str | None
    needs_rollback: bool
    rollback_exc_is_caught: bool
    refused: str | None
    """What the next statement in the outer block raised (``None``: it ran)."""
    exit_error: str | None
    rows_unchanged: bool

    @property
    def shape(self) -> tuple[Any, ...]:
        """What Django and we must agree on (the exit differs on purpose: ADR-0011 D3)."""
        return self.caught, self.needs_rollback, self.refused, self.rows_unchanged


def _sync_inner(shape: str) -> Any:
    if shape == "direct":
        return contextlib.nullcontext()
    return transaction.atomic(using=ALIAS, savepoint=shape == "nested-savepoint")


def _django_mark(shape: str) -> MarkSide:
    before = table_rows()
    caught: BaseException | None = None
    refused: str | None = None
    with transaction.atomic(using=ALIAS):
        try:
            with _sync_inner(shape):
                Book.objects.update(**FAILING_UPDATE)
        except IntegrityError as exc:
            caught = exc
        connection = cast(Any, connections[ALIAS])
        needs_rollback = connection.needs_rollback
        same = caught is not None and connection.rollback_exc is caught
        try:
            Book.objects.count()
        except Exception as exc:
            refused = type(exc).__name__
    return MarkSide(
        None if caught is None else type(caught).__name__,
        needs_rollback,
        same,
        refused,
        None,
        table_rows() == before,
    )


def _async_inner(shape: str) -> Any:
    if shape == "direct":
        return contextlib.nullcontext()
    return async_atomic(ALIAS, savepoint=shape == "nested-savepoint")


async def _our_mark(shape: str) -> MarkSide:

    before = await in_sync(table_rows)
    caught: BaseException | None = None
    exit_error: str | None = None
    needs_rollback = same = False
    refused: BaseException | None = None
    try:
        async with async_atomic(ALIAS):
            try:
                async with _async_inner(shape):
                    queryset = Book.objects.all()
                    core = update_queryset_core(queryset, FAILING_UPDATE, ALIAS)
                    await run_core(core, ALIAS)
            except IntegrityError as exc:
                caught = exc
            state = block_state()
            needs_rollback = state.needs_rollback
            same = caught is not None and state.rollback_exc is caught
            refused = await raised_by(run_core(count_core(Book.objects.all().query), ALIAS))
    except Exception as exc:
        exit_error = type(exc).__name__
    return MarkSide(
        None if caught is None else type(caught).__name__,
        needs_rollback,
        same,
        None if refused is None else type(refused).__name__,
        exit_error,
        await in_sync(table_rows) == before,
    )


@dataclass(frozen=True)
class MarkPair:
    django: MarkSide
    ours: MarkSide


async def compare_marks(shape: str) -> MarkPair:
    django = await in_sync(lambda: _django_mark(shape))
    return MarkPair(django, await _our_mark(shape))


# -- gather inside a block ----------------------------------------------------------------------
def marked(core: Core[Any]) -> Core[Any]:
    """``core`` under ``MarkForRollbackOnError`` (as the Collector's fast path runs a delete)."""
    return (yield MarkForRollbackOnError(core))


@dataclass(frozen=True)
class Gathered:
    errors: list[str | None]
    needs_rollback: bool
    later_count: int | None
    exit_error: str | None
    rows_unchanged: bool


async def gathered_in_a_block() -> Gathered:
    """Two marked deletes (``_raw_delete`` and ``delete_batch`` of comments) and an ``update()`` in
    ``gather`` children of the task that owns an ``async_atomic`` block."""

    before = await in_sync(table_rows)
    pk_list = await in_sync(lambda: _pks(Comment))
    exit_error: str | None = None
    needs_rollback = False
    later: int | None = None
    names: list[str | None] = []
    try:
        async with async_atomic(ALIAS):
            outcomes = await asyncio.gather(
                run_core(marked(raw_delete_core(Comment.objects.all())), ALIAS),
                run_core(marked(delete_batch_core(Comment, pk_list)), ALIAS),
                run_core(update_queryset_core(Book.objects.all(), {"pages": 1}, ALIAS), ALIAS),
                return_exceptions=True,
            )
            names = [
                type(outcome).__name__ if isinstance(outcome, BaseException) else None
                for outcome in outcomes
            ]
            needs_rollback = block_state().needs_rollback
            later = await run_core(count_core(Comment.objects.all().query), ALIAS)
    except Exception as exc:
        exit_error = type(exc).__name__
    return Gathered(names, needs_rollback, later, exit_error, await in_sync(table_rows) == before)


async def seeded_comment_count() -> int:
    return await in_sync(lambda: Comment.objects.count())


# -- the sync runner serving the write requests -------------------------------------------------
def _comment_delete(queryset: QuerySet[Any]) -> Core[Any]:
    compiled = yield Compile(delete_query(queryset), ResultKind.ROWCOUNT)
    return (yield Execute(compiled))


def _failing_update() -> Core[Any]:
    """One ROWCOUNT UPDATE that violates NOT NULL, through ``update_core`` (driven inside the
    compile scope of the alias's compile-only wrapper, as ``run_core`` drives it)."""
    return (yield from update_core(update_query(Book.objects.all(), FAILING_UPDATE), ALIAS))


def _catching(request: Any) -> Core[Any]:
    try:
        return (yield request)
    except Exception as exc:
        return type(exc).__name__


@dataclass(frozen=True)
class SyncServed:
    result: Any
    expected: Any = None
    in_atomic_block: bool = False
    needs_rollback: bool = False
    rows_unchanged: bool = True


def _sync_rowcount(wrapper: Any) -> SyncServed:
    expected = Comment.objects.filter(body__startswith="on book-1").count()
    with transaction.atomic(using=ALIAS):
        result = run_core_sync(
            _comment_delete(Comment.objects.filter(body__startswith="on book-1")),
            ALIAS,
            wrapper=wrapper,
        )
        transaction.set_rollback(True, using=ALIAS)
    return SyncServed(typed(result), typed(expected))


def _sync_empty(wrapper: Any) -> SyncServed:
    core = _comment_delete(Comment.objects.filter(pk__in=[]))
    return SyncServed(run_core_sync(core, ALIAS, wrapper=wrapper))


def _delete_then_fail() -> Core[Any]:
    """Two statements: a DELETE that succeeds, then the failing UPDATE."""
    yield from _comment_delete(Comment.objects.filter(body__startswith="on book-1"))
    return (yield from _failing_update())


def _sync_atomic_failure(wrapper: Any) -> SyncServed:
    before = table_rows()
    result = run_core_sync(_catching(Atomic(_delete_then_fail(), False)), ALIAS, wrapper=wrapper)
    connection = connections[ALIAS]
    return SyncServed(
        result, None, connection.in_atomic_block, connection.needs_rollback, table_rows() == before
    )


def _sync_mark_failure(wrapper: Any) -> SyncServed:
    with transaction.atomic(using=ALIAS):
        core = _catching(MarkForRollbackOnError(_failing_update()))
        result = run_core_sync(core, ALIAS, wrapper=wrapper)
        connection = connections[ALIAS]
        served = SyncServed(result, None, connection.in_atomic_block, connection.needs_rollback)
    return served


def _sync_update(wrapper: Any) -> SyncServed:
    """``update_queryset_core`` of an MTI update (pk pre-select, ancestor UPDATE) driven by the sync
    runner, beside Django's own ``update()``; both rolled back."""
    django = _django_side(lambda: Restaurant.objects.all().update(name="synced", seats=7))

    def ours() -> Any:
        queryset = Restaurant.objects.all()
        core = update_queryset_core(queryset, {"name": "synced", "seats": 7}, ALIAS)
        return run_core_sync(core, ALIAS, wrapper=wrapper)

    return SyncServed(_django_side(ours), django)


def _sync_signal(wrapper: Any) -> SyncServed:
    signal = Signal()
    calls: list[dict[str, Any]] = []

    def receiver(**kwargs: Any) -> str:
        calls.append(kwargs)
        return "pong"

    signal.connect(receiver, weak=False)
    core = _catching(SendSignal(signal, Book, {"using": ALIAS}))
    answer = run_core_sync(core, ALIAS, wrapper=wrapper)
    return SyncServed(
        (answer == [(receiver, "pong")], [(call["sender"], call["using"]) for call in calls]),
        (True, [(Book, ALIAS)]),
    )


SYNC_SCENARIOS: dict[str, Callable[[Any], SyncServed]] = {
    "rowcount": _sync_rowcount,
    "empty": _sync_empty,
    "atomic-failure": _sync_atomic_failure,
    "mark-failure": _sync_mark_failure,
    "signal": _sync_signal,
    "update": _sync_update,
}


async def sync_served(name: str) -> SyncServed:
    """The scenario on Django's sync connection in a worker thread, its cores driven inside the
    compile scope of the alias's compile-only wrapper (obtained here, in the event loop)."""
    await lifecycle.ensure_driver(ALIAS)
    wrapper = lifecycle.compile_wrapper(ALIAS)
    return await in_sync(lambda: SYNC_SCENARIOS[name](wrapper))

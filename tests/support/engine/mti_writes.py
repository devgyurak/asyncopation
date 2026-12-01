"""An UPDATE of an MTI ancestor that is OFF the primary-key chain (review M6 of #22), over the
throwaway models of ``tests.support.engine.mti_models``: the unit traces of ``update_core`` on a
compile-only wrapper (``drive_scripted``), and the live comparison of ``update_queryset_core``
with Django's own ``QuerySet.update`` on tables the integration fixture creates and drops.

Every function only observes and returns an outcome; the tests assert."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, cast

from django.db import connections, transaction
from django.db.models import QuerySet

from asyncopation.engine.runner import run_core
from asyncopation.engine.write import update_core, update_queryset_core
from tests.support.compile_wrappers import make_wrapper
from tests.support.engine.mti_models import MODELS, Base, Extra, Kid
from tests.support.engine.writes import WriteTrace, drive_scripted, mysql_wrapper, update_query
from tests.support.seeded import in_sync

ALIAS = "default"

KID_ROWS = [(1, 11), (2, 12)]
"""What the pk SELECT answers: ``Kid``'s pk (= ``Base``'s) and ``Extra``'s pk, which differ."""

WRAPPERS: dict[str, Callable[[str], Any]] = {"postgresql": make_wrapper, "mysql": mysql_wrapper}


def kids(alias: str) -> QuerySet[Kid]:
    return Kid.objects.using(alias).filter(seats__gte=0)


def kid_update_trace(
    alias: str, values: dict[str, Any], answers: list[Any], backend: str
) -> WriteTrace:
    """``update_core`` of ``kids(alias).update(**values)`` on the ``backend`` compile-only wrapper,
    the pk SELECT answered by ``KID_ROWS`` and each UPDATE by ``answers``."""
    query = update_query(kids(alias), values)
    return drive_scripted(
        update_core(query, alias), alias, [KID_ROWS, *answers], wrapper=WRAPPERS[backend](alias)
    )


# -- the live comparison ------------------------------------------------------------------------
EXTRA_ONLY = 4
"""``Extra`` rows that belong to no ``Kid``, created first: a ``Kid``'s ``Extra`` pk then differs
from its own pk (``Base``'s), so an ancestor UPDATE filtered by the wrong column changes the wrong
rows."""

LIVE_UPDATES: dict[str, tuple[Callable[[], QuerySet[Any]], dict[str, Any]]] = {
    "off-chain-ancestor": (lambda: Kid.objects.filter(seats__gte=1), {"label": "renamed"}),
    "both-ancestors": (lambda: Kid.objects.filter(seats__gte=1), {"title": "t", "label": "l"}),
    "all-three-tables": (
        lambda: Kid.objects.filter(seats__lte=1),
        {"title": "t", "label": "l", "seats": 9},
    ),
    "no-match": (lambda: Kid.objects.filter(seats__gt=99), {"label": "renamed"}),
}


def create_tables() -> None:
    """Create the tables (sync schema editor) and the rows: ``EXTRA_ONLY`` lone ``Extra`` rows, a
    lone ``Base`` row, then three kids with 0, 1 and 2 seats."""
    with connections[ALIAS].schema_editor() as editor:
        for model in MODELS:
            editor.create_model(model)
    for number in range(EXTRA_ONLY):
        Extra.objects.create(label=f"lone-{number}")
    Base.objects.create(title="lone")
    for seats in range(3):
        Kid.objects.create(title=f"kid-{seats}", label=f"kid-{seats}", seats=seats)


@contextmanager
def tables_created(
    create: Callable[[], None] | None = None, drop: Callable[[], None] | None = None
) -> Generator[None]:
    """The tables and rows for the block, dropped afterwards. A ``create_tables`` that fails
    part-way drops what it created; an error of that cleanup never replaces the creation error,
    and one of the final drop never replaces an error of the block. ``create`` / ``drop`` replace
    ``create_tables`` / ``drop_tables`` (the support unit test passes fakes)."""
    create = create_tables if create is None else create
    drop = drop_tables if drop is None else drop
    try:
        create()
    except BaseException as creating:
        try:
            drop()
        except Exception as dropping:
            creating.add_note(f"dropping the tables afterwards also failed: {dropping!r}")
        raise
    try:
        yield
    except BaseException as failing:
        try:
            drop()
        except Exception as dropping:
            failing.add_note(f"dropping the tables afterwards also failed: {dropping!r}")
        raise
    drop()


def drop_tables() -> None:
    """Drop the tables that exist (a ``create_tables`` that failed part-way leaves some out)."""
    existing = set(connections[ALIAS].introspection.table_names())
    with connections[ALIAS].schema_editor() as editor:
        for model in reversed(MODELS):
            if model._meta.db_table in existing:
                editor.delete_model(model)


def table_rows() -> dict[str, list[tuple[Any, ...]]]:
    return {
        model._meta.label: list(cast(Any, model)._base_manager.order_by("pk").values_list())
        for model in MODELS
    }


@dataclass(frozen=True)
class Side:
    result: tuple[str, Any]
    rows: dict[str, list[tuple[Any, ...]]]


@dataclass(frozen=True)
class MtiPair:
    django: Side
    ours: Side
    seed: dict[str, list[tuple[Any, ...]]]

    @property
    def changed(self) -> bool:
        return self.django.rows != self.seed


def _typed(value: Any) -> tuple[str, Any]:
    return type(value).__name__, value


def _django_side(name: str) -> Side:
    """Django's ``update()`` inside a block that is rolled back after reading."""
    build, values = LIVE_UPDATES[name]
    with transaction.atomic(using=ALIAS):
        result = build().update(**values)
        side = Side(_typed(result), table_rows())
        transaction.set_rollback(True, using=ALIAS)
    return side


async def compare_mti_update(name: str) -> MtiPair:
    """Django's ``update()`` (rolled back), then ``update_queryset_core`` through ``run_core`` in
    autocommit, on the same rows."""
    seed = await in_sync(table_rows)
    django = await in_sync(lambda: _django_side(name))
    build, values = LIVE_UPDATES[name]
    queryset = build()
    result = await run_core(update_queryset_core(queryset, values, queryset.db), ALIAS)
    return MtiPair(django, Side(_typed(result), await in_sync(table_rows)), seed)

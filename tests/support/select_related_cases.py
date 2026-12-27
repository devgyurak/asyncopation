"""Cases and outcome probes for the select_related differential tests (#12)."""

from __future__ import annotations

from typing import Any

from django.db.models import QuerySet

from harness.catalog.models import Book
from tests.support.differential import DifferentialResult, Outcome, run_differential
from tests.support.evaluators import Evaluator
from tests.support.snapshot import Snapshot, related_snapshot
from tests.support.strategies import ROOTS
from tests.support.unions import union_of


def none_depths(outcome: Outcome, *path: str) -> frozenset[int]:
    """The depths (1 = the first relation of `path`) at which the cached relation along `path` of
    some row (of a list outcome, or the one row of a single one) was loaded as None. A relation
    that was not loaded, or a back-reference to an object already on the path, ends the walk
    without a depth."""
    rows = (
        (outcome.snapshot[1],)
        if outcome.snapshot and outcome.snapshot[0] == "single"
        else outcome.rows
    )
    depths = {_none_depth(row, path) for row in rows}
    return frozenset(depth for depth in depths if depth is not None)


def _none_depth(row: Snapshot, path: tuple[str, ...]) -> int | None:
    for depth in range(1, len(path) + 1):
        try:
            related = related_snapshot(row, *path[:depth])
        except (KeyError, LookupError):  # not loaded, or walking into a back-reference
            return None
        if related is None:
            return depth
        if related[0] == "<ref>":
            return None
    return None


def annotation_set_flags(outcome: Outcome, name: str) -> frozenset[bool]:
    """Whether each row carries the attribute `name` (a FilteredRelation's select_related sets it
    only on rows whose relation matched); both values: some rows have it, others do not."""
    return frozenset(any(n == name for n, _type, _value in row[2]) for row in outcome.rows)


def union_then_select_related() -> QuerySet[Any]:
    """select_related after a union (Django refuses it while building: NotSupportedError)."""
    union = union_of(Book.objects.filter(pk__lt=5), Book.objects.filter(pk__gt=95))
    return union.select_related("author")


def select_related_paths(qs: QuerySet[Any]) -> frozenset[str]:
    """Every path `qs.query.select_related` follows (intermediate relations included); empty when
    it is False (none) or True (the no-argument form)."""
    tree = qs.query.select_related
    return frozenset(_paths(tree, "")) if isinstance(tree, dict) else frozenset()


def _paths(tree: dict[str, Any], prefix: str) -> list[str]:
    found = []
    for name, subtree in tree.items():
        path = f"{prefix}{name}"
        found.append(path)
        found.extend(_paths(subtree, f"{path}__"))
    return found


def every_root_path() -> list[tuple[str, str]]:
    """(root, select_related path) for every path of `ROOTS` (example-based compile checks)."""
    return [(root, path) for root, (_model, paths, _orderings) in ROOTS.items() for path in paths]


def root_path_columns(root: str, path: str | None) -> int:
    """How many columns the SELECT of `root.select_related(path)` has (`None`: the root alone),
    compiled with the PostgreSQL compile-only wrapper on an alias of its own (no database)."""
    from asyncopation.engine.compiled import compile_query
    from tests.support.compile_wrappers import clear_alias, make_wrapper

    alias = f"rooted-{root}-{path}"
    try:
        qs = ROOTS[root][0]._default_manager.using(alias)  # ty: ignore[invalid-argument-type]
        qs = qs if path is None else qs.select_related(path)
        return compile_query(qs, make_wrapper(alias), alias=alias, autocommit=True).col_count
    finally:
        clear_alias(alias)


async def aobjects_differential(model: type[Any]) -> DifferentialResult:
    """Sync `list(model.objects.all())` against `await model.aobjects.alist()` (ADR-0009: the
    descriptor binds to the class it is read from, a multi-table child included)."""
    evaluator = Evaluator("aobjects", list, lambda _qs: model.aobjects.alist())
    return await run_differential(model._default_manager.all, evaluator)

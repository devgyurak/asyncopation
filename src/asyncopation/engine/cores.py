"""Sans-I/O cores of the read operations that are not plain ``alist`` (ADR-0007, ADR-0008 Decision 4).

``count_core`` is ``Query.get_count``, ``aggregation_core`` is ``Query.get_aggregation`` and
``exists_core`` is ``Query.has_results``; the Django-side logic lives in
``asyncopation._django.aggregation`` (ported without its I/O). Each core yields ``Compile`` /
``Execute`` / ``Convert`` requests, so a runner decides how they run.

``get_core`` is ``QuerySet.get`` as a scopeless core (one ``Evaluate``, or an ``Await`` of the declared ``aget()``, driven by
``run_scopeless_core``), for the ``fetch_one`` of the ``afetch()`` fetchers (ADR-0010 Decision 8);
its pure halves are ``_django.query.get_clone`` / ``get_limit`` / ``get_result``. ``in_bulk_core`` is
``QuerySet.in_bulk`` the same way, for ``ain_bulk()`` and the deferred-field ``fetch_many``.
"""

# Ported from django/db/models/sql/query.py::Query.get_aggregation, Query.get_count, Query.has_results @ 6.1.3
# Changes: the I/O of each is a request (`Execute`, and `Convert` for the row conversion, which must
# run outside `compile_scope`); the query rewrite and the conversion live in `_django/aggregation.py`.
# Ported from django/db/models/query.py::QuerySet.in_bulk @ 6.1.3
# Changes: `connections[self.db].ops.bulk_batch_size()` is a `BatchSize` request and each evaluation an
# `Evaluate`; the rest lives in `_django/in_bulk.py`.
# Ported from django/db/models/query.py::QuerySet.get @ 6.1.3
# Changes: the declared `aget()` of the class is an `Await` (ADR-0023 Decision 11); `len(clone)` is an `Evaluate` request; a select-for-update QuerySet is refused before it
# (Django reads `connections[alias].features` for it, which a scopeless core cannot reach). With
# `missing`, no row returns a `NoRow` instead of raising `DoesNotExist`, so the forward
# `fetch_one` core can tell Django's no-row outcome from one raised while materializing (ADR-0010
# Decision 8).

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, NoReturn

from asyncopation._django import aggregation, in_bulk, reads
from asyncopation._django import query as dq
from asyncopation._django.own_reads import own_read
from asyncopation.engine.compiled import ResultKind
from asyncopation.engine.runner import Await, BatchSize, Compile, Convert, Core, Evaluate, Execute

__all__ = [
    "NoRow",
    "aggregation_core",
    "count_core",
    "exists_core",
    "explain_core",
    "get_core",
    "in_bulk_core",
    "raise_no_row",
]


@dataclass(frozen=True, slots=True)
class NoRow:
    """``get()`` found no row; ``model`` is its QuerySet's (Django's ``DoesNotExist`` is that
    model's, which a ``get_queryset`` override may make a proxy)."""

    model: Any
    error: BaseException | None = None
    """What the project's own ``aget()`` raised."""


def raise_no_row(outcome: NoRow) -> NoReturn:
    """The ``DoesNotExist`` of ``outcome``: the project's own, or Django's with its message."""
    error = outcome.error or dq.does_not_exist(outcome.model)
    try:
        raise error
    finally:
        del outcome, error  # the traceback holds this frame


def aggregation_core(query: Any, aggregate_exprs: dict[str, Any]) -> Core[dict[str, Any]]:
    """``Query.get_aggregation(using, aggregate_exprs)``.

    ``query`` is mutated exactly as Django mutates ``self``: callers pass a clone (``count_core`` does,
    and ``aaggregate`` as ``QuerySet.aggregate`` does).
    """
    if not aggregate_exprs:
        return {}
    outer_query, elide_empty, empty_set_result = aggregation.prepare_aggregation(
        query, aggregate_exprs
    )
    compiled = yield Compile(outer_query, ResultKind.SINGLE, elide_empty)
    row = yield Execute(compiled)
    # The conversion runs user `from_db_value` code: the runner serves it outside any compile scope.
    result = yield Convert(compiled, outer_query, row, empty_set_result)
    return result


def count_core(query: Any) -> Core[int]:
    """``Query.get_count(using)``: ``COUNT(*)`` over a clone of ``query``."""
    clone, exprs = aggregation.count_query(query)
    result = yield from aggregation_core(clone, exprs)
    return result["__count"]


def exists_core(query: Any) -> Core[bool]:
    """``Query.has_results(using)``: whether the ``LIMIT 1`` form of ``query`` returns a row."""
    compiled = yield Compile(aggregation.exists_query(query), ResultKind.SINGLE)
    row = yield Execute(compiled)
    return bool(row)


def explain_core(query: Any) -> Core[list[str]]:
    """``SQLCompiler.explain_query`` of a query with ``explain_info`` (``_django.reads.explain_query``):
    the lines of the plan."""
    compiled = yield Compile(query, ResultKind.MULTI)
    rows = yield Execute(compiled)
    return reads.explain_lines(rows, query.explain_info.format)


def in_bulk_core(bulk: in_bulk.InBulk) -> Core[dict[Any, Any]]:
    """``QuerySet.in_bulk`` as a scopeless core: one ``BatchSize``, then one ``Evaluate`` per batch, or
    one ``Evaluate`` without an ``id_list``."""
    if bulk.id_list is None:
        return in_bulk.result(bulk, (yield Evaluate(in_bulk.whole(bulk))))
    assert bulk.alias is not None  # there is an `id_list`
    batch_size = yield BatchSize(bulk.alias, bulk.batch_fields, len(bulk.id_list))
    rows: list[Any] = []
    for queryset in in_bulk.batches(bulk, batch_size):
        rows += yield Evaluate(queryset)
    return in_bulk.result(bulk, rows)


def get_core(
    queryset: Any,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    *,
    missing: NoRow | None = None,
    mode: Any = None,
) -> Core[Any]:
    """``QuerySet.get(*args, **kwargs)``: the one matching object, or Django's ``DoesNotExist`` /
    ``MultipleObjectsReturned``. With ``missing``, no row returns it instead of
    raising, so a caller can tell the no-row outcome from a ``DoesNotExist`` raised while the rows
    were materialized. ``mode`` is the object's fetch mode instead of ``FETCH_RAISE_PEERS`` (the
    ContentType rows of a process-global cache). A select-for-update QuerySet raises ``NotImplementedError`` before any
    request. The declared ``aget()`` of the QuerySet's class is an ``Await`` (ADR-0023 Decision 11): a
    ``DoesNotExist`` of it is the no-row outcome, and ``missing`` keeps it."""
    if dq.select_for_update(queryset):
        raise NotImplementedError(
            "get() of a select_for_update() QuerySet is not supported here: Django reads the"
            " connection's features for it (a base manager that selects for update cannot be"
            " used by afetch())"
        )
    if own_read(queryset, "get", "loading a relation or a deferred field"):
        try:
            return (yield Await(lambda: queryset.aget(*args, **kwargs)))
        except queryset.model.DoesNotExist as error:
            if missing is None:
                raise
            return NoRow(missing.model, error)
    clone = dq.get_clone(queryset, args, kwargs)
    if mode is not None:
        dq.set_fetch_mode(clone, mode)
    limit = dq.get_limit(clone, supports_limit=None)
    rows = yield Evaluate(clone)
    if not rows and missing is not None:
        return missing
    return dq.get_result(queryset.model, rows, limit)

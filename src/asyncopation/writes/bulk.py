"""``QuerySet.bulk_create`` as two sans-I/O generators (ADR-0014 Decision 7)."""

# Ported from django/db/models/query.py::QuerySet.bulk_create, QuerySet._handle_order_with_respect_to, QuerySet._batched_insert @ 6.1.3
# Changes: `prepare_core` (driven by `run_scopeless_core`) is everything before the first INSERT, so the
# `_order` query runs before the transaction of a mixed call, not in it; `insert_all_core` (driven by
# `run_core`) runs the INSERTs, and each `transaction.atomic` is an `Atomic` request;
# deferred fields are loaded right before the stretch that reads them.

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from asyncopation._django import create as dc
from asyncopation._django import save as ds
from asyncopation.engine.runner import Atomic, Core, Evaluate, InScope
from asyncopation.engine.write import insert_core
from asyncopation.writes.deferred import load_core, load_deferred

__all__ = ["insert_all_core", "prepare_core"]


def prepare_core(
    bulk: dc.BulkCreate, objs: list[Any], *, ignore_conflicts: bool, update_conflicts: bool
) -> Core[None]:
    """Check the options, split ``objs`` by pk and number them (``order_with_respect_to``)."""
    bulk.on_conflict = yield InScope(
        bulk.using,
        lambda _wrapper: dc.bulk_create_options(bulk, ignore_conflicts, update_conflicts),
    )
    bulk.objs_with_pk, bulk.objs_without_pk = bulk.queryset._prepare_for_bulk_create(objs)
    for obj in objs:
        yield from load_core(obj, ds.deferred_among(obj, ds.order_attnames(bulk.queryset.model)))
    orders = dc.next_orders(bulk, objs)
    if orders is not None:
        dc.assign_orders(orders, (yield Evaluate(orders.queryset)))


def insert_all_core(bulk: dc.BulkCreate) -> Core[None]:
    """Insert the objects of ``bulk``, those that have a pk first."""
    if bulk.objs_with_pk and bulk.objs_without_pk:
        yield Atomic(_insert_all(bulk), savepoint=False)
    else:
        yield from _insert_all(bulk)


def _insert_all(bulk: dc.BulkCreate) -> Generator[Any, Any, None]:
    for objs, with_pk in ((bulk.objs_with_pk, True), (bulk.objs_without_pk, False)):
        if not objs:
            continue
        batches, returning_fields = dc.batches(bulk, objs, with_pk=with_pk)
        inserts = _batched_insert(bulk, batches, returning_fields, with_pk=with_pk)
        if len(batches) > 1:
            returned = yield Atomic(inserts, savepoint=False)
        else:
            returned = yield from inserts
        dc.assign_returned(bulk, objs, returned, with_pk=with_pk, returning=bool(returning_fields))


def _batched_insert(
    bulk: dc.BulkCreate, batches: list[list[Any]], returning_fields: Any, *, with_pk: bool
) -> Generator[Any, Any, list[Any]]:
    inserted_rows: list[Any] = []
    for batch in batches:
        read = ds.read_by(dc.insert_fields(bulk.queryset.model, with_pk=with_pk), add=True)
        for obj in batch:
            yield from load_deferred(obj, read)
        query = dc.bulk_insert_query(bulk, batch, with_pk=with_pk)
        inserted_rows.extend((yield from insert_core(query, returning_fields)))
    return inserted_rows

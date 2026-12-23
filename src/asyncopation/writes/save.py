"""The save core: ``Model.save_base`` as a sans-I/O generator (ADR-0014 Decision 4).

Driven by ``engine.runner.run_core`` on the alias of the save. The signals, the block around the
statements and every statement are requests; the synchronous stretches between them are in
``asyncopation._django.save`` and run inside ``compile_scope``, as the ``field.pre_save()`` calls that
Django's INSERT compiler makes do.
"""

# Ported from django/db/models/base.py::Model.save_base, Model._save_parents, Model._save_table, Model._do_update, Model._do_insert @ 6.1.3
# Changes: each signal is a `SendSignal`, `transaction.atomic` an `Atomic`, `mark_for_rollback_on_error` a
# `MarkForRollbackOnError`; a signal nobody listens to is not sent; each query is a core or a `Returning`; `raw` is not ported;
# a deferred field is loaded right before the stretch that reads it (`Scopeless`).

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from django.db.models import signals

from asyncopation._django import reads
from asyncopation._django import save as ds
from asyncopation.engine.cores import aggregation_core, exists_core
from asyncopation.engine.runner import Atomic, Core, MarkForRollbackOnError, SendSignal
from asyncopation.engine.write import insert_core, update_returning_core
from asyncopation.writes.deferred import load_deferred

__all__ = ["save_core"]


def save_core(obj: Any, save: ds.SavePlan) -> Core[None]:
    """``obj.save_base(...)`` with the arguments of ``save``."""
    using, update_fields = save.using, save.update_fields
    cls = origin = obj.__class__
    # Skip proxies, but keep the origin as the proxy model.
    if cls._meta.proxy:
        cls = cls._meta.concrete_model
    meta = cls._meta
    named = {"instance": obj, "raw": False, "using": using, "update_fields": update_fields}
    if not meta.auto_created and signals.pre_save.has_listeners(origin):
        yield SendSignal(signals.pre_save, origin, named)
    # A transaction isn't needed if one query is issued.
    statements = _statements(obj, cls, save)
    if meta.parents:
        updated = yield Atomic(statements, savepoint=False)
    else:
        updated = yield MarkForRollbackOnError(statements)
    # Store the database on which the object was saved
    obj._state.db = using
    # Once saved, this is no longer a to-be-added instance.
    obj._state.adding = False

    # Signal that the save is complete
    if not meta.auto_created and signals.post_save.has_listeners(origin):
        yield SendSignal(signals.post_save, origin, {**named, "created": not updated})


def _statements(obj: Any, cls: Any, save: ds.SavePlan) -> Generator[Any, Any, bool]:
    """The body of ``save_base``'s block: whether the row of ``cls`` was updated."""
    # Validate force insert only when parents are inserted.
    force_insert = obj._validate_force_insert(save.force_insert)
    parent_inserted = yield from _save_parents(obj, cls, save, force_insert, {})
    return (
        yield from _save_table(obj, cls, save, force_insert=bool(force_insert) or parent_inserted)
    )


def _save_parents(
    obj: Any,
    cls: Any,
    save: ds.SavePlan,
    force_insert: tuple[Any, ...],
    updated_parents: dict[Any, bool],
) -> Generator[Any, Any, bool]:
    """Save all the parents of cls using values from obj."""
    inserted = False
    parent_save = ds.parent_plan(save)
    for parent, field in cls._meta.parents.items():
        yield from _load_links(obj, parent, field)
        ds.sync_parent_link(obj, parent, field)
        if (parent_updated := updated_parents.get(parent)) is None:
            parent_inserted = yield from _save_parents(
                obj, parent, save, force_insert, updated_parents
            )
            updated = yield from _save_table(
                obj,
                parent,
                parent_save,
                force_insert=parent_inserted or issubclass(parent, force_insert),
            )
            if not updated:
                inserted = True
            updated_parents[parent] = updated
        elif not parent_updated:
            inserted = True
        ds.link_parent(obj, parent, field)
    return inserted


def _load_links(obj: Any, parent: Any, field: Any) -> Generator[Any, Any, None]:
    """What ``sync_parent_link`` reads: the parent's key, and the link when there is no key."""
    if field:
        yield from load_deferred(obj, [parent._meta.pk.attname])
        if getattr(obj, parent._meta.pk.attname) is None:
            yield from load_deferred(obj, [field.attname])


def _save_table(
    obj: Any, cls: Any, save: ds.SavePlan, *, force_insert: bool
) -> Generator[Any, Any, bool]:
    """Do the heavy-lifting involved in saving. Update or insert the data for a single table."""
    table = ds.table_write(obj, cls, save, force_insert=force_insert)
    # If possible, try an UPDATE. If that doesn't update anything, do an INSERT.
    if table.try_update:
        yield from load_deferred(obj, ds.read_by(table.fields, add=False))
        update = ds.updates_row(obj, table, save)
        results = yield from _do_update(obj, update, save)
        if results:
            obj._assign_returned_values(results[0], update.returning_fields)
            return True
        error = ds.missing_row(obj, save)
        if error is not None:
            raise error
    yield from load_deferred(obj, ds.order_attnames(cls))
    next_order = ds.next_order_query(obj, cls, save.using)
    if next_order is not None:
        queryset, aggregate = next_order
        answer = yield from aggregation_core(*reads.aggregate_query(queryset, (), aggregate))
        obj._order = answer["_order__max"]
    yield from load_deferred(obj, ds.read_by(ds.inserted_fields(table), add=True))
    query, returning_fields = ds.insert_query(obj, table, save.using)
    results = yield from insert_core(query, returning_fields)
    if results:
        obj._assign_returned_values(results[0], returning_fields)
    return False


def _do_update(obj: Any, update: ds.Update, save: ds.SavePlan) -> Generator[Any, Any, list[Any]]:
    """Try to update the model. Return a list of updated fields if the model was updated (if an update
    query was done and a matching row was found in the DB)."""
    filtered = update.filtered
    if not update.values:
        # We can end up here when saving a model in inheritance chain where update_fields doesn't
        # target any field in current model. In that case we just say the update succeeded. Another
        # case ending up here is a model with just PK - in that case check that the PK still exists.
        if save.update_fields is not None or (yield from exists_core(filtered.query)):
            return [()]
        return []
    if obj._meta.select_on_save and not update.forced:
        # It may happen that the object is deleted from the DB right after this check, causing the
        # subsequent UPDATE to return zero matching rows. The same result can occur in some rare cases
        # when the database returns zero despite the UPDATE being executed successfully (a row is
        # matched and updated). In order to distinguish these two cases, the object's existence in the
        # database is again checked for if the UPDATE query returns 0.
        if not (yield from exists_core(filtered.query)):
            return []
        results = yield from _update(update, save)
        if results:
            return results
        return [()] if (yield from exists_core(filtered.query)) else []
    return (yield from _update(update, save))


def _update(update: ds.Update, save: ds.SavePlan) -> Generator[Any, Any, list[Any]]:
    return (
        yield from update_returning_core(
            ds.update_query(update), save.using, update.returning_fields
        )
    )

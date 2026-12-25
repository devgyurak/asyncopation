"""The delete core: Django's ``Collector.delete`` as a sans-I/O generator (ADR-0013 Decision 5).

Driven by ``engine.runner.run_core`` on the plan's alias. It reads only the plan, model ``_meta``
and the signal registry: the single-object fast path is one ``MarkForRollbackOnError`` around a
``delete_batch`` core; otherwise one ``Atomic(savepoint=False)`` whose nested core sends
``pre_delete`` (``SendSignal``), runs the fast deletes, the field updates and the per-model
``delete_batch`` cores, and sends ``post_delete``. The pks are reset by the entry function once the
run returned, outside ``compile_scope``.
"""

# Ported from django/db/models/deletion.py::Collector.delete @ 6.1.3
# Changes: the instances are sorted and the models ordered in the collect phase (`DeletionPlan`);
# `transaction.mark_for_rollback_on_error` / `atomic(savepoint=False)` are the
# `MarkForRollbackOnError` / `Atomic` requests around nested cores; `signals.*.send` is a
# `SendSignal` request (`Signal.asend`), yielded only while the signal has live receivers for the
# model, checked per instance (asend's own no-receiver return, without the request); `_raw_delete`, `QuerySet.update`, `update_batch` and
# `delete_batch` are the engine's write cores; the lazy field-update QuerySets were combined in
# the collect phase; the reversed instance lists are reversed copies (the plan is not mutated);
# the final pk reset is the entry function's (`asyncopation.deletion.api`).

from __future__ import annotations

from collections import Counter
from functools import partial
from typing import Any

from django.db.models import signals

from asyncopation._django import create as dc
from asyncopation._django import deletion as dd
from asyncopation.deletion.plan import DeletionPlan
from asyncopation.engine.runner import Atomic, Await, Core, MarkForRollbackOnError, SendSignal
from asyncopation.engine.write import (
    delete_batch_core,
    raw_delete_core,
    update_batch_core,
    update_queryset_core,
)

__all__ = ["delete_core"]


def delete_core(plan: DeletionPlan) -> Core[tuple[int, dict[str, int]]]:
    """``Collector.delete()`` of the collector ``plan`` was taken from, without its pk reset."""
    # Optimize for the case with a single obj and no dependencies
    if len(plan.data) == 1 and len(plan.data[0].instances) == 1:
        deletion = plan.data[0]
        model = deletion.model
        instance = deletion.instances[0]
        if dd.CollectorState(plan.using, plan.origin).can_fast_delete(instance):
            count = yield MarkForRollbackOnError(delete_batch_core(model, [deletion.pks[0]]))
            return count, {model._meta.label: count}

    deleted_counter = yield Atomic(_delete_in_block(plan), savepoint=False)
    return sum(deleted_counter.values()), dict(deleted_counter)


def _delete_in_block(plan: DeletionPlan) -> Core[Counter[str]]:
    """The body of ``Collector.delete``'s ``atomic(savepoint=False)`` block."""
    using = plan.using
    # number of objects deleted for each model label
    deleted_counter: Counter[str] = Counter()

    # send pre_delete signals (only to live receivers: `Signal.asend` returns at once without them)
    for deletion in plan.data:
        if not deletion.model._meta.auto_created:
            for obj in deletion.instances:
                if signals.pre_delete.has_listeners(deletion.model):
                    yield _signal(signals.pre_delete, deletion.model, obj, plan)

    # fast deletes
    for qs in plan.fast_deletes:
        count = yield from raw_delete_core(qs)
        if count:
            deleted_counter[qs.model._meta.label] += count

    # update fields
    for update in plan.field_updates:
        values = {update.field.name: update.value}
        if update.queryset is not None:
            if dc.queryset_version(update.queryset, "update"):
                yield Await(partial(update.queryset.aupdate, **values))
            else:
                yield from update_queryset_core(update.queryset, values, using)
        if update.model is not None:
            yield from update_batch_core(update.model, list(update.pks), values, using)

    # delete instances (reverse instance collections)
    for deletion in plan.data:
        model = deletion.model
        count = yield from delete_batch_core(model, list(reversed(deletion.pks)))
        if count:
            deleted_counter[model._meta.label] += count

        if not model._meta.auto_created:
            for obj in reversed(deletion.instances):
                if signals.post_delete.has_listeners(model):
                    yield _signal(signals.post_delete, model, obj, plan)
    return deleted_counter


def _signal(signal: Any, model: Any, obj: Any, plan: DeletionPlan) -> SendSignal:
    return SendSignal(signal, model, {"instance": obj, "using": plan.using, "origin": plan.origin})

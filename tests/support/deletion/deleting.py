"""Drive the delete core over a plan without a database (ADR-0013 Decision 5, unit level).

Plans come from the collect core over the in-memory store (``planned``) or are built by hand
(``single_rim_plan``, the single-object fast path, which a QuerySet delete never reaches: such a
model is fast-deleted as a QuerySet). ``drive_delete`` is ``drive_scripted`` of
``tests/support/engine/writes.py``: ``Execute`` takes the next scripted row count, ``SendSignal`` is
answered by ``[]`` and recorded. ``receivers=True`` connects no-op receivers for every sender while
the core runs (not while the plan was collected), so the same plan is signalled.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.db.models import signals

from asyncopation.deletion.delete import delete_core
from asyncopation.deletion.plan import DeletionPlan, ModelDeletion
from asyncopation.engine.runner import Atomic, SendSignal
from harness.catalog.models import Rim
from tests.support.deletion.scripted import our_collect, receivers_connected
from tests.support.engine.writes import WriteTrace, drive_scripted

HUB_2_ANSWERS = [3, 1, 1, 1, 1, 3]
"""Row counts of hub-2's statements in order: the Rim fast delete, the three field updates
(nulled, defaulted, set_to), the Hub and the Spoke deletes."""

HUB_2_DELETE_REQUESTS = [
    "Atomic",
    "Compile", "Execute",  # the Rim fast delete
    "MarkForRollbackOnError", "Compile", "Execute",  # Fallback.nulled = NULL (lazy QuerySet)
    "Compile", "Execute",  # Fallback.defaulted = -1 (evaluated objects: update_batch)
    "MarkForRollbackOnError", "Compile", "Execute",  # Fallback.set_to = -2 (lazy QuerySet)
    "Compile", "Execute",  # the Hub delete
    "Compile", "Execute",  # the Spoke delete
]  # fmt: skip
"""Without receivers: no ``SendSignal`` at all (``Signal.asend`` would return early, review M3)."""

HUB_2_DELETE_REQUESTS_WITH_RECEIVERS = [
    "Atomic",
    *["SendSignal"] * 4,  # pre_delete: the hub, then its 3 spokes
    "Compile", "Execute",  # the Rim fast delete
    "MarkForRollbackOnError", "Compile", "Execute",  # Fallback.nulled = NULL (lazy QuerySet)
    "Compile", "Execute",  # Fallback.defaulted = -1 (evaluated objects: update_batch)
    "MarkForRollbackOnError", "Compile", "Execute",  # Fallback.set_to = -2 (lazy QuerySet)
    "Compile", "Execute", "SendSignal",  # the Hub delete, post_delete
    "Compile", "Execute", *["SendSignal"] * 3,  # the Spoke delete, post_delete x3
]  # fmt: skip
"""With receivers for every sender connected while the core runs (the plan is the same)."""


def planned(case: str, alias: str, variant: str = "postgresql") -> DeletionPlan:
    """The plan the collect core builds for ``case`` (it must not fail)."""
    run = our_collect(case, alias, variant)
    if run.error is not None:
        raise AssertionError(f"collecting {case} failed: {run.error!r}")
    return run.plan


def drive_delete(
    plan: DeletionPlan, alias: str, answers: list[Any], *, receivers: bool = False
) -> WriteTrace:
    with receivers_connected(receivers):
        return drive_scripted(delete_core(plan), alias, answers)


def single_rim_plan(alias: str) -> DeletionPlan:
    """One ``Rim`` instance and nothing else: ``Collector.delete``'s single-object case."""
    rim = Rim(pk=301, spoke_id=101, label="rim-1")
    rim._state.adding = False
    rim._state.db = alias
    return DeletionPlan(
        using=alias,
        origin=None,
        data=(ModelDeletion(Rim, (rim,), (rim.pk,)),),
        fast_deletes=(),
        field_updates=(),
        dependencies={},
    )


@dataclass(frozen=True)
class SignalCall:
    signal: str
    sender: str
    instance: Any
    named: tuple[str, ...]
    using: Any
    origin: Any


def signal_calls(trace: WriteTrace) -> list[SignalCall]:
    """Every ``SendSignal`` request: which signal, the sender's label, the instance's pk, the
    sorted argument names, ``using`` and ``origin``."""
    names = {id(signals.pre_delete): "pre_delete", id(signals.post_delete): "post_delete"}
    return [
        SignalCall(
            names.get(id(request.signal), repr(request.signal)),
            request.sender._meta.label,
            request.named["instance"].pk,
            tuple(sorted(request.named)),
            request.named["using"],
            request.named["origin"],
        )
        for request in trace.requests
        if isinstance(request, SendSignal)
    ]


def signal_order(trace: WriteTrace) -> list[tuple[str, str, Any]]:
    return [(call.signal, call.sender, call.instance) for call in signal_calls(trace)]


def first_atomic_savepoint(trace: WriteTrace) -> bool | None:
    """``savepoint`` of the first ``Atomic`` request (``None`` when there is none)."""
    atomics = [request for request in trace.requests if isinstance(request, Atomic)]
    return atomics[0].savepoint if atomics else None


def plan_snapshot(plan: DeletionPlan) -> tuple[Any, ...]:
    """What the delete core must leave unchanged: every model's instances (identity and pk), pks,
    fast deletes and field updates."""
    return (
        tuple(
            (
                d.model,
                tuple(id(obj) for obj in d.instances),
                tuple(obj.pk for obj in d.instances),
                d.pks,
            )
            for d in plan.data
        ),
        tuple(id(qs) for qs in plan.fast_deletes),
        plan.field_updates,
    )


def instance_pks(plan: DeletionPlan) -> list[Any]:
    return [obj.pk for d in plan.data for obj in d.instances]


def result_items(trace: WriteTrace) -> tuple[Any, list[tuple[str, int]]]:
    """The core's result with the per-model dict as an ordered item list."""
    total, per_model = trace.result
    return total, list(per_model.items())

"""``aprefetch_related_objects()``: ``prefetch_related`` for objects that are loaded already (ADR-0010
Decision 6)."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from asyncopation._django import query as dq
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation.engine.prefetch import prefetch_core
from asyncopation.engine.runner import run_scopeless_core
from asyncopation.errors import SyncEvaluationError

__all__ = ["aprefetch_related_objects"]


async def aprefetch_related_objects(
    model_instances: Collection[Any] | None, *related_lookups: Any
) -> None:
    """Load the relations ``related_lookups`` names for every one of ``model_instances``, one query per
    relation, as ``prefetch_related_objects()`` of Django does: names, nested ones and ``Prefetch`` objects.

    The instances may come from ``aq()`` or from Django's own ORM; like Django, it takes them to be of one
    model. A relation that is loaded already costs no query. The objects it loads raise on an implicit
    query, as every object Asyncopation loads, whatever the fetch mode of ``model_instances`` is; those keep
    theirs. A QuerySet that would be read synchronously is refused: pass the list ``alist()`` returned.
    """
    if _is_lazy(model_instances):
        raise SyncEvaluationError(
            "aprefetch_related_objects() takes loaded objects: pass the list that `await aq(qs).alist()`"
            " returned, not the QuerySet"
        )
    await run_scopeless_core(
        prefetch_core(model_instances or (), *related_lookups, mode=FETCH_RAISE_PEERS)
    )


def _is_lazy(instances: Any) -> bool:
    """An ``aq()`` wrapper (found by its method: this layer is below it), evaluated or not, or a QuerySet of
    Django that reading would evaluate."""
    return hasattr(type(instances), "alist") or dq.runs_a_query(instances)

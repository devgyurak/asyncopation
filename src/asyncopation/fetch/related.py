"""``aprefetch_related_objects()``: ``prefetch_related`` for objects that are loaded already (ADR-0010
Decision 6)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation.engine.prefetch import prefetch_core
from asyncopation.engine.runner import run_scopeless_core

__all__ = ["aprefetch_related_objects"]


async def aprefetch_related_objects(
    model_instances: Sequence[Any] | None, *related_lookups: Any
) -> None:
    """Load the relations ``related_lookups`` names for every one of ``model_instances``, one query per
    relation, as ``prefetch_related_objects()`` of Django does: names, nested ones and ``Prefetch`` objects.

    The instances may come from ``aq()`` or from Django's own ORM; like Django, it takes them to be of one
    model. A relation that is loaded already costs no query. The objects it loads raise on an implicit
    query, as every object Asyncopation loads, whatever the fetch mode of ``model_instances`` is.
    """
    await run_scopeless_core(
        prefetch_core(model_instances or (), *related_lookups, mode=FETCH_RAISE_PEERS)
    )

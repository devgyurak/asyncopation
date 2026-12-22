"""The single-level prefetch core (ADR-0010 Decision 6, ADR-0007 Decision 1 amendment of #14).

``prefetch_level_core(instances, name)`` is Django's ``prefetch_related_objects(instances, name)``
for one plain lookup and one level, ``prefetch_one_level`` with ``single=True`` included: the
many-path of the relation fetchers that ``afetch()`` ports (#15), and the core ``prefetch``
extends in #17 (nested lookups, ``Prefetch``, ``to_attr``, many-valued relations). It yields one
``Evaluate`` and is driven by ``engine.runner.run_scopeless_core``, so its synchronous stretches
(user managers, routers, ``get_prefetch_querysets``) see Django's real connection registry.

A cancelled or failed run assigns nothing: relation caches are filled only after the evaluation.
The ``_prefetched_objects_cache = {}`` that Django's preparation loop sets on the instances before
the query may remain (empty, as after a prefetch that found nothing).

The loaded objects get the fetch mode of the first instance, as Django's ``get_queryset`` gives
them, unless the caller passes ``mode``: ``afetch()`` passes ``FETCH_RAISE_PEERS`` (ADR-0010
Decision 3), which is set on the level's QuerySet before its evaluation, so the objects it loads
share one peers list whatever the instances' mode. The caller also loads any deferred key attname
first (Decision 2): instances with one are refused.
"""

# Ported from django/db/models/query.py::prefetch_related_objects, prefetch_one_level @ 6.1.3
# Changes: `list(rel_qs)` is an `Evaluate` request; the logic before and after it lives in
# `_django/prefetch.py` (see its header for what this single-level port leaves out). An optional
# `mode` replaces the fetch mode Django's `get_queryset` copies from the first instance.

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from asyncopation._django import prefetch
from asyncopation._django import query as dq
from asyncopation.engine.runner import Core, Evaluate

__all__ = ["prefetch_level_core"]


def prefetch_level_core(
    instances: Sequence[Any], name: str, *, mode: Any = None
) -> Core[list[Any]]:
    """Fill the ``name`` relation cache of ``instances`` in one query; the related objects loaded.
    ``mode`` (a Django fetch mode) is the one the loaded objects get instead of the first
    instance's."""
    level = prefetch.prepare_level(instances, name)
    if level is None:
        return []
    if mode is not None:
        dq.set_fetch_mode(level.queryset, mode)  # the level's own fresh QuerySet
    all_related_objects = yield Evaluate(level.queryset)
    return prefetch.assign_level(level, all_related_objects)

"""The single-level prefetch core (ADR-0010 Decision 6, ADR-0007 Decision 1 amendment of #14).

``prefetch_level_core(instances, name)`` is Django's ``prefetch_related_objects(instances, name)``
for one plain lookup and one level, ``prefetch_one_level`` with ``single=True`` included: the
many-path of the relation fetchers that ``afetch()`` ports (#15), and the core ``prefetch``
extends in #17 (nested lookups, ``Prefetch``, ``to_attr``, many-valued relations). It yields one
``Evaluate`` (a generic foreign key: one per content type, plus the ContentType rows a cold cache
misses) and is driven by ``engine.runner.run_scopeless_core``, so its synchronous stretches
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
# Ported from django/contrib/contenttypes/fields.py::GenericForeignKeyDescriptor.get_prefetch_querysets @ 6.1.3
# Changes: each `get_content_type` is `content_type_core` (one `Evaluate` on a cache miss, where
# Django queries) and `ret_val.extend(queryset)` an `Evaluate` per content type; the content types
# `gfk_key` looks up are loaded before the first assignment, and so are the ones of the loaded
# objects' models (ADR-0010 Decision 7).

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from asyncopation._django import contenttypes, generic, prefetch
from asyncopation._django import query as dq
from asyncopation.engine.content_types import cache_target_types, content_type_core
from asyncopation.engine.runner import Core, Evaluate

__all__ = ["prefetch_level_core"]


def prefetch_level_core(
    instances: Sequence[Any], name: str, *, mode: Any = None
) -> Core[list[Any]]:
    """Fill the ``name`` relation cache of ``instances`` in one query (a generic foreign key: one per
    content type, each after its ContentType's on a cold cache); the related objects loaded.
    ``mode`` (a Django fetch mode) is the one the loaded objects get instead of the first
    instance's."""
    level = prefetch.prepare_level(instances, name)
    if level is None:
        return []
    if isinstance(level, prefetch.GenericLevel):
        return (yield from _generic_level_core(level, name, mode or level.mode))
    if mode is not None:
        dq.set_fetch_mode(level.queryset, mode)  # the level's own fresh QuerySet
    all_related_objects = yield Evaluate(level.queryset)
    return prefetch.assign_level(level, all_related_objects)


def _generic_level_core(level: prefetch.GenericLevel, name: str, mode: Any) -> Core[list[Any]]:
    """``GenericForeignKeyDescriptor.get_prefetch_querysets``' loop over the content types, then the
    assignment; nothing is assigned before the last statement."""
    all_related_objects: list[Any] = []
    for group in level.groups:
        ct = yield from content_type_core(contenttypes.by_id(group.using, group.ct_id))
        queryset = generic.target_queryset(ct, group)
        prefetch.refuse_queryset(queryset, name)
        dq.set_fetch_mode(queryset, mode)  # the group's own fresh QuerySet
        all_related_objects.extend((yield Evaluate(queryset)))
    # `gfk_key` looks each instance's content type up on that instance's own alias.
    match_keys: list[Any] = []
    for key, alias in zip(level.keys, level.aliases, strict=True):
        ct_id = key[0]
        ct = None
        if ct_id is not None:
            ct = yield from content_type_core(contenttypes.by_id(alias, ct_id))
        match_keys.append(generic.instance_key(key, ct))
    yield from cache_target_types(all_related_objects, level.field.for_concrete_model)
    return prefetch.assign_level(level.matched(match_keys), all_related_objects)

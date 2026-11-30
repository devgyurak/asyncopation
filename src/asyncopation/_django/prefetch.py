"""The pure halves of Django's single-level prefetch (ADR-0010 Decisions 5, 6 and 8; ADR-0007 D5).

``prefetch_related_objects(instances, name)`` for one plain lookup and ``prefetch_one_level`` for
``single=True`` are split at their one I/O call, ``list(rel_qs)``: :func:`prepare_level` is
everything before it (the preparation loop, ``get_prefetcher``, the second ``is_fetched`` filter
and the prefetcher's ``get_prefetch_querysets``), :func:`assign_level` everything after it. The
generator that yields the evaluation lives in ``asyncopation.engine.prefetch_level``. Nothing here
runs I/O or awaits: the plain forward foreign key's ``get_prefetch_querysets`` only builds its
QuerySet. Relations whose ``get_prefetch_querysets`` evaluate inside (one-to-one, reverse
one-to-one, GenericForeignKey) and the many-valued ones (#17) are refused before any I/O.
"""

# Ported from django/db/models/query.py::prefetch_related_objects, prefetch_one_level @ 6.1.3
# Changes: one plain lookup (a name, no `Prefetch`), one level: the lookup loop, `done_queries`,
# auto lookups and the descent to deeper levels are #17's. The `else` branch of an already fetched
# level is not ported: at the last level its list is discarded. `list(rel_qs)` is the caller's
# (an `Evaluate` request); `prefetch_one_level` is split around it. A QuerySet with its own
# `prefetch_related` lookups, a `single=False` prefetcher and a prefetcher other than a plain
# forward foreign key raise NotImplementedError before any I/O. Assignment skips an instance whose
# relation was cached while the evaluation was awaited (ADR-0010 Decision 8), never overwriting it.

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from django.core import exceptions
from django.db.models.constants import LOOKUP_SEP
from django.db.models.fields.related_descriptors import ForwardManyToOneDescriptor
from django.db.models.query import get_prefetcher, normalize_prefetch_lookups  # ty: ignore[missing-module-member] - missing from django-types

__all__ = ["Level", "assign_level", "prepare_level"]


@dataclass(frozen=True, slots=True)
class Level:
    """One prepared level: the instances to fill, the QuerySet to evaluate for them and what
    ``get_prefetch_querysets`` returned with it."""

    instances: list[Any]
    queryset: Any
    rel_obj_attr: Callable[[Any], Any]
    instance_attr: Callable[[Any], Any]
    single: bool
    cache_name: str
    is_descriptor: bool
    lookup: Any
    is_fetched: Callable[[Any], bool]


def _refuse_unsupported(prefetcher: Any, lookup: Any) -> None:
    """Only the plain forward foreign key is ported so far: its ``get_prefetch_querysets`` builds a
    QuerySet without evaluating it (ADR-0010 Decision 6)."""
    plain_fk = (
        isinstance(prefetcher, ForwardManyToOneDescriptor)
        and prefetcher.field.remote_field.multiple
    )
    if not plain_fk:
        raise NotImplementedError(
            f"asyncopation cannot prefetch {lookup.prefetch_through!r} yet: only a plain forward"
            " foreign key is supported (issue #15)"
        )


def prepare_level(model_instances: Sequence[Any], lookup_name: str) -> Level | None:
    """``prefetch_related_objects(model_instances, lookup_name)`` up to the evaluation of
    ``prefetch_one_level``; ``None`` when there is nothing to fetch."""
    if not model_instances:
        return None  # nothing to do

    (lookup,) = normalize_prefetch_lookups([lookup_name])
    through_attrs = lookup.prefetch_through.split(LOOKUP_SEP)
    if len(through_attrs) != 1:
        raise NotImplementedError(
            f"asyncopation cannot prefetch the nested lookup {lookup_name!r} yet (issue #17)"
        )
    obj_list = model_instances
    level, through_attr = 0, through_attrs[0]

    # Prepare objects:
    for obj in obj_list:
        # Since prefetching can re-use instances, it is possible to have the same instance multiple
        # times in obj_list, so obj might already be prepared.
        if not hasattr(obj, "_prefetched_objects_cache"):
            try:
                obj._prefetched_objects_cache = {}
            except (AttributeError, TypeError):
                # Not model instances (values_list(flat=True) items, a foreign QuerySet subclass):
                # prefetch_related() makes no sense, so quit.
                return None

    # We assume that objects retrieved are homogeneous (which is the premise of prefetch_related),
    # so what applies to first object applies to all.
    first_obj = next(iter(obj_list))
    to_attr = lookup.get_current_to_attr(level)[0]
    # django-types declares the fourth item a bool; it is the `is_fetched(instance)` callable.
    found: Any = get_prefetcher(first_obj, through_attr, to_attr)
    prefetcher, _descriptor, attr_found, is_fetched = found

    if not attr_found:
        raise AttributeError(
            f"Cannot find '{through_attr}' on {first_obj.__class__.__name__} object,"
            f" '{lookup.prefetch_through}' is an invalid parameter to prefetch_related()"
        )

    if prefetcher is None:
        # Last one, this *must* resolve to something that supports prefetching.
        raise ValueError(
            f"'{lookup.prefetch_through}' does not resolve to an item that supports prefetching"
            " - this is an invalid parameter to prefetch_related()."
        )

    obj_to_fetch = [obj for obj in obj_list if not is_fetched(obj)]
    if not obj_to_fetch:
        return None

    # prefetch_one_level, up to `list(rel_qs)`.
    _refuse_unsupported(prefetcher, lookup)
    (
        rel_qs,
        rel_obj_attr,
        instance_attr,
        single,
        cache_name,
        is_descriptor,
    ) = prefetcher.get_prefetch_querysets(obj_to_fetch, lookup.get_current_querysets(level))
    # Django merges a manager's own prefetch_related lookups into the next levels (#17).
    if getattr(rel_qs, "_prefetch_related_lookups", ()):
        raise NotImplementedError(
            "asyncopation cannot prefetch through a manager whose QuerySet has its own"
            " prefetch_related lookups yet (issue #17)"
        )
    if not single:
        raise NotImplementedError(
            f"asyncopation cannot prefetch the many-valued {lookup_name!r} yet (issue #17)"
        )
    return Level(
        instances=obj_to_fetch,
        queryset=rel_qs,
        rel_obj_attr=rel_obj_attr,
        instance_attr=instance_attr,
        single=single,
        cache_name=cache_name,
        is_descriptor=is_descriptor,
        lookup=lookup,
        is_fetched=is_fetched,
    )


def assign_level(level: Level, all_related_objects: list[Any]) -> list[Any]:
    """``prefetch_one_level`` after ``list(rel_qs)``, for a single-valued relation: fill each
    instance's cache from ``all_related_objects`` and return them.

    An instance whose relation became cached while the evaluation was awaited (a sibling task's
    assignment, a concurrent load) is skipped, never overwritten (ADR-0010 Decision 8).
    """
    rel_obj_cache: dict[Any, list[Any]] = {}
    for rel_obj in all_related_objects:
        rel_attr_val = level.rel_obj_attr(rel_obj)
        rel_obj_cache.setdefault(rel_attr_val, []).append(rel_obj)

    to_attr, as_attr = level.lookup.get_current_to_attr(0)
    # Make sure `to_attr` does not conflict with a field.
    if as_attr and level.instances:
        model = level.instances[0].__class__
        try:
            model._meta.get_field(to_attr)
        except exceptions.FieldDoesNotExist:
            pass
        else:
            msg = "to_attr={} conflicts with a field on the {} model."
            raise ValueError(msg.format(to_attr, model.__name__))

    for obj in level.instances:
        if level.is_fetched(obj):
            continue  # cached during the await: keep it (ADR-0010 Decision 8)
        instance_attr_val = level.instance_attr(obj)
        vals = rel_obj_cache.get(instance_attr_val, [])
        val = vals[0] if vals else None
        if as_attr:
            # A to_attr has been given for the prefetch.
            setattr(obj, to_attr, val)
        elif level.is_descriptor:
            # cache_name points to a field name in obj. This field is a descriptor for a related
            # object.
            setattr(obj, level.cache_name, val)
        else:
            # No to_attr has been given for this prefetch operation and the cache_name does not
            # point to a descriptor. Store the value of the field in the object's field cache.
            obj._state.fields_cache[level.cache_name] = val
    return all_related_objects

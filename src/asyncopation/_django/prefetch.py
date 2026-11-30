"""The pure halves of Django's single-level prefetch (ADR-0010 Decisions 5, 6 and 8; ADR-0007 D5).

``prefetch_related_objects(instances, name)`` for one plain lookup and ``prefetch_one_level`` for
``single=True`` are split at their one I/O call, ``list(rel_qs)``: :func:`prepare_level` is
everything before it (the preparation loop, ``get_prefetcher``, the second ``is_fetched`` filter
and the prefetcher's ``get_prefetch_querysets``), :func:`assign_level` everything after it. The
generator that yields the evaluation lives in ``asyncopation.engine.prefetch_level``.

No awaits, and no I/O on the paths it accepts: the plain forward foreign key's
``get_prefetch_querysets`` only builds its QuerySet (it reads the instances' FK attnames, so a
deferred one is refused first: ``afetch()`` loads it beforehand, ADR-0010 Decision 2), and a
deferred concrete field named as the lookup is refused with Django's own ``ValueError`` without
being loaded. Relations whose ``get_prefetch_querysets`` evaluate inside (one-to-one, reverse
one-to-one, GenericForeignKey) and the many-valued ones (#17) are refused before any I/O. Other
attributes named as the lookup are read with ``getattr`` as Django's ``get_prefetcher`` reads them:
a related manager is built (no I/O), a property runs user code. These Django functions are called
as they are and pinned by their AST (tests/support/ported_drift.py ``REUSED``).
"""

# Ported from django/db/models/query.py::prefetch_related_objects, prefetch_one_level @ 6.1.3
# Changes: one plain lookup (a name, no `Prefetch`), one level: the lookup loop, `done_queries`,
# auto lookups and the descent to deeper levels are #17's. The `else` branch of an already fetched
# level is not ported: at the last level its list is discarded. `list(rel_qs)` is the caller's
# (an `Evaluate` request); `prefetch_one_level` is split around it. A QuerySet with its own
# `prefetch_related` lookups, a `single=False` prefetcher and a prefetcher other than a plain
# forward foreign key raise NotImplementedError before any I/O, and so do instances whose FK attname
# is deferred; a deferred concrete field named as the lookup raises Django's ValueError without being
# loaded (Django loads it, then raises). Assignment skips an instance whose relation was cached, or
# whose key changed, while the evaluation was awaited (ADR-0010 Decision 8): it is never
# overwritten, and a re-keyed one is left uncached instead of getting `None` for a new key the batch
# did not fetch. Branches only #17 reaches (`single=False`, `to_attr`, a descriptor cache name) are
# kept for structure and untested until then.

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from django.core import exceptions
from django.db.models.constants import LOOKUP_SEP
from django.db.models.fields.related_descriptors import ForwardManyToOneDescriptor
from django.db.models.query import get_prefetcher, normalize_prefetch_lookups  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.query_utils import DeferredAttribute

__all__ = ["Level", "assign_level", "prepare_level"]


@dataclass(frozen=True, slots=True)
class Level:
    """One prepared level: the instances to fill, the QuerySet to evaluate for them and what
    ``get_prefetch_querysets`` returned with it."""

    instances: list[Any]
    keys: list[Any]  # `instance_attr(obj)` of each instance when the QuerySet was built
    queryset: Any
    rel_obj_attr: Callable[[Any], Any]
    instance_attr: Callable[[Any], Any]
    single: bool
    cache_name: str
    is_descriptor: bool
    lookup: Any
    level: int
    is_fetched: Callable[[Any], bool]


def _refuse_unsupported(prefetcher: Any, lookup: Any, instances: list[Any]) -> None:
    """Only the plain forward foreign key is ported so far: its ``get_prefetch_querysets`` builds a
    QuerySet without evaluating it (ADR-0010 Decision 6), from the instances' FK attnames, which
    must be loaded (a deferred one would be fetched through the instance's fetch mode)."""
    plain_fk = (
        isinstance(prefetcher, ForwardManyToOneDescriptor)
        and prefetcher.field.remote_field.multiple
    )
    if not plain_fk:
        raise NotImplementedError(
            f"asyncopation cannot prefetch {lookup.prefetch_through!r} yet: only a plain forward"
            " foreign key is supported (issue #15)"
        )
    attnames = {field.attname for field in prefetcher.field.local_related_fields}
    if any(attnames & instance.get_deferred_fields() for instance in instances):
        raise NotImplementedError(
            f"asyncopation cannot prefetch {lookup.prefetch_through!r} of instances whose"
            f" {sorted(attnames)} is deferred: load it first (afetch() does, issue #15)"
        )


def _does_not_resolve(lookup: Any) -> ValueError:
    return ValueError(
        f"'{lookup.prefetch_through}' does not resolve to an item that supports prefetching"
        " - this is an invalid parameter to prefetch_related()."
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
    if isinstance(getattr(first_obj.__class__, through_attr, None), DeferredAttribute):
        # A concrete field: `get_prefetcher` would read its value (loading it when deferred), and
        # no field value supports prefetching, so Django ends in the ValueError below.
        raise _does_not_resolve(lookup)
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
        raise _does_not_resolve(lookup)

    obj_to_fetch = [obj for obj in obj_list if not is_fetched(obj)]
    if not obj_to_fetch:
        return None

    # prefetch_one_level, up to `list(rel_qs)`.
    _refuse_unsupported(prefetcher, lookup, obj_to_fetch)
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
    if not single:  # a many-valued prefetcher: #17 (unreachable past the plain-FK check)
        raise NotImplementedError(
            f"asyncopation cannot prefetch the many-valued {lookup_name!r} yet (issue #17)"
        )
    return Level(
        instances=obj_to_fetch,
        keys=[instance_attr(obj) for obj in obj_to_fetch],
        queryset=rel_qs,
        rel_obj_attr=rel_obj_attr,
        instance_attr=instance_attr,
        single=single,
        cache_name=cache_name,
        is_descriptor=is_descriptor,
        lookup=lookup,
        level=level,
        is_fetched=is_fetched,
    )


def assign_level(level: Level, all_related_objects: list[Any]) -> list[Any]:
    """``prefetch_one_level`` after ``list(rel_qs)``, for a single-valued relation: fill each
    instance's cache from ``all_related_objects`` and return them.

    An instance whose relation became cached while the evaluation was awaited (a sibling task's
    assignment, a concurrent load) is skipped, never overwritten, and so is one whose key changed
    (a sibling task's ``book.author_id = x``, which caches nothing). The rows were fetched for the
    old keys and the assignment looks each instance up by its key at assignment, as Django's loop
    does, so a new key the batch did not fetch would get ``None`` cached although its related row
    may exist (and a new key a peer had would get that object); a re-keyed instance is left uncached
    in both cases, so a later load fetches its current key (ADR-0010 Decision 8).
    """
    rel_obj_cache: dict[Any, list[Any]] = {}
    for rel_obj in all_related_objects:
        rel_attr_val = level.rel_obj_attr(rel_obj)
        rel_obj_cache.setdefault(rel_attr_val, []).append(rel_obj)

    to_attr, as_attr = level.lookup.get_current_to_attr(level.level)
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

    for obj, key in zip(level.instances, level.keys, strict=True):
        instance_attr_val = level.instance_attr(obj)
        if level.is_fetched(obj) or instance_attr_val != key:
            continue  # cached, or re-keyed, during the await: leave it (ADR-0010 Decision 8)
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

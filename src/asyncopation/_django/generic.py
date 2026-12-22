"""The pure halves of Django's generic foreign key fetcher for ``afetch()`` and ``prefetch_related``
(ADR-0010 Decisions 2, 6, 7 and 8).

``GenericForeignKeyDescriptor`` runs a query wherever its ContentType cache misses: in ``__get__``'s
match check of a cached object, in ``fetch_one`` before the target's query, per content type in
``get_prefetch_querysets`` and while ``prefetch_one_level`` matches the loaded objects with their
instances. Here each of those points returns ``contenttypes.LoadContentType`` instead; the callers
(``fetch.api``, ``fetch.generic``, ``engine.prefetch``) run that query and go on.

No awaits, no I/O, and no import of ``django.contrib.contenttypes``: the descriptor is given.
"""

# Ported from django/contrib/contenttypes/fields.py::GenericForeignKeyDescriptor.__get__, GenericForeignKeyDescriptor.fetch_one, GenericForeignKeyDescriptor.fetch_many, GenericForeignKeyDescriptor.get_prefetch_querysets, GenericForeignKey.get_content_type @ 6.1.3
# Changes: `__get__` stops at `fetch_mode.fetch()` (FETCH), at a deferred attname (`LoadAttname`)
# and at a ContentType cache miss (`LoadContentType`); `get_content_type` is
# `contenttypes.by_id` / `for_model` with Django's alias for each call. `fetch_one` is split around
# its two queries, its assignment re-checks the key and the cache entry (ADR-0010 Decision 8; the
# entry, not `is_cached`: `fetch_one` replaces a stale cached object). `get_prefetch_querysets` is
# split into the grouping (`group_instances`), one QuerySet per content type (`target_queryset`) and
# the two match keys (`target_key`, `instance_key`); its `querysets` branch (`GenericPrefetch`) is
# in `engine.prefetch`. `fetch_many`'s first line is `_django.fetch.missing_instances`.

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from asyncopation._django import contenttypes
from asyncopation._django.contenttypes import LoadContentType
from asyncopation._django.fetch import (
    DEFERRED,
    FETCH,
    UNCACHED,
    Fetcher,
    LoadAttname,
    deferred_read,
    generic_key,
    key_fields,
)

__all__ = [
    "Group",
    "cached_entry",
    "fetch_one_assign",
    "fetch_one_key",
    "generic_after_fetch",
    "generic_before_fetch",
    "group_instances",
    "instance_key",
    "one_queryset",
    "target_key",
    "target_queryset",
]


def generic_before_fetch(fetcher: Fetcher, instance: Any) -> Any:
    """``__get__`` up to ``fetch_mode.fetch()``: the cached object when its content type and pk still
    match (or a cached ``None``), :data:`FETCH`, or what must be loaded before it can tell
    (:class:`LoadAttname`, ``LoadContentType``)."""
    gfk = fetcher.descriptor.field
    ct_field, fk_field = key_fields(fetcher.descriptor)
    # Django reads the content type id with `getattr(..., None)`: a deferred one is loaded, except
    # on an unsaved instance, whose AttributeError that default swallows.
    ct_deferred = deferred_read((ct_field,), instance)
    if ct_deferred is not None and instance._is_pk_set():
        return LoadAttname(instance, ct_deferred)
    ct_id = None if ct_deferred is not None else getattr(instance, ct_field.attname)
    fk_deferred = deferred_read((fk_field,), instance)
    if fk_deferred is not None:
        return LoadAttname(instance, fk_deferred)
    pk_val = getattr(instance, gfk.fk_field)

    rel_obj = gfk.get_cached_value(instance, default=None)
    if rel_obj is None and gfk.is_cached(instance):
        return rel_obj
    if rel_obj is not None:
        ct = contenttypes.for_model(rel_obj._state.db, rel_obj, gfk.for_concrete_model)
        if isinstance(ct, LoadContentType):
            return ct
        ct_match = ct_id == ct.id
        pk_match = ct_match and rel_obj._meta.pk.to_python(pk_val) == rel_obj.pk
        if pk_match:
            return rel_obj
    return FETCH


def generic_after_fetch(fetcher: Fetcher, instance: Any) -> Any:
    """``__get__`` after ``fetch()``: the cached value as it is (``fetch_many`` leaves a stale object
    cached and Django returns it)."""
    return fetcher.descriptor.field.get_cached_value(instance)


# -- fetch_one ---------------------------------------------------------------------------------


def cached_entry(fetcher: Fetcher, instance: Any) -> Any:
    """The relation cache entry (:data:`UNCACHED` when there is none): ``fetch_one`` replaces the
    very entry it started from."""
    return fetcher.cache.get_cached_value(instance, default=UNCACHED)


def fetch_one_key(key: Any) -> tuple[Any, Any]:
    """The content type id and the target's pk ``fetch_one`` reads, from ``Fetcher.key`` (an unsaved
    instance without its content type attname has none)."""
    return (None, None) if key is DEFERRED else key


def one_queryset(ct: Any, using: str | None) -> Any:
    """``ContentType.get_object_for_this_type``'s QuerySet, before its ``get()``."""
    return ct.model_class()._base_manager.using(using)


def fetch_one_assign(fetcher: Fetcher, instance: Any, key: Any, entry: Any, rel_obj: Any) -> bool:
    """The end of ``fetch_one``: cache ``rel_obj`` unless another task changed the key or the cache
    entry during the await (Decision 8). Whether it assigned."""
    if cached_entry(fetcher, instance) is not entry or fetcher.key(instance) != key:
        return False
    fetcher.descriptor.field.set_cached_value(instance, rel_obj)
    return True


# -- get_prefetch_querysets --------------------------------------------------------------------


@dataclass(slots=True)
class Group:
    """The instances of one content type: the target pks and the alias its lookup uses."""

    ct_id: Any
    using: str | None = None
    fkeys: set[Any] = field(default_factory=set)


def group_instances(descriptor: Any, instances: Sequence[Any]) -> list[Group]:
    """``get_prefetch_querysets``' grouping: one group per content type, in order of first
    appearance; an instance without a content type or a target pk is in none."""
    groups: dict[Any, Group] = {}
    for instance in instances:
        ct_id, fk_val = generic_key(descriptor, instance)
        if ct_id is not None and fk_val is not None:
            group = groups.setdefault(ct_id, Group(ct_id))
            group.fkeys.add(fk_val)
            # We need one instance for each group in order to get the right db (Django: the last).
            group.using = instance._state.db
    return list(groups.values())


def target_queryset(ct: Any, group: Group) -> Any:
    """The QuerySet of one group (routed without hints, as Django's)."""
    return ct.get_all_objects_for_this_type(pk__in=group.fkeys)


def target_key(obj: Any) -> tuple[Any, type]:
    """``rel_obj_attr``: the pk as a string and the class."""
    return obj._meta.pk.value_to_string(obj), obj.__class__


def instance_key(key: tuple[Any, Any], ct: Any) -> tuple[str, Any] | None:
    """``gfk_key`` for an instance's ``(content type id, target pk)`` and its ContentType."""
    ct_id, fk_val = key
    return None if ct_id is None else (str(fk_val), ct.model_class())

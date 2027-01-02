"""``prefetch_related`` as a sans-I/O core (ADR-0010 Decision 6, ADR-0007 Decision 1).

``prefetch_core(instances, *lookups)`` is Django's ``prefetch_related_objects(instances, *lookups)``:
string lookups and ``Prefetch`` objects, nested ones, ``to_attr``, custom QuerySets, every relation
Django defines, and the lookups the related managers add. ``engine.evaluate.evaluate_list`` runs it
for the lookups of a QuerySet, so every evaluation (``alist()``, ``aget()``, an ``Evaluate`` request)
prefetches, ``afetch()``'s many-path runs it for one relation, as ``fetch_many`` does, and
``aprefetch_related_objects()`` for instances the caller has.

It is driven by ``engine.runner.run_scopeless_core``, so its synchronous stretches (user managers,
routers, the related managers' code) see Django's real connection registry. It yields one
``Evaluate`` per level (a generic foreign key: one per content type) and, before each point where
Django would query implicitly, the load of what is missing:

- a deferred key attname of the instances, or of the loaded objects: one query for all of them;
- the ContentType rows a generic relation or generic foreign key looks up;
- ``InScope`` for the places that read the connection: the ordering of a sliced ``Prefetch``
  queryset, and the quoted columns and match values of a many-to-many.

A cancelled or failed run assigns nothing on the level it was loading; the levels before it stay
loaded, as after an error in Django. The ``_prefetched_objects_cache = {}`` of the preparation loop
may remain.

The loaded objects get the fetch mode Django gives them (the first instance's for a single-valued
relation, the QuerySet's own for a many-valued one) unless the caller passes ``mode``: ``alist()``,
``afetch()`` and ``aprefetch_related_objects()`` pass ``FETCH_RAISE_PEERS`` (Decisions 1 and 3), which is set on each level's QuerySet
before its evaluation, so the objects of a level share one peers list.
"""

# Ported from django/db/models/query.py::prefetch_related_objects, prefetch_one_level @ 6.1.3
# Changes: `list(rel_qs)` is an `Evaluate` request; the logic before and after it lives in
# `_django/prefetch.py`. A deferred key is loaded for every instance at once before Django's code
# reads it, a ContentType before the related manager looks it up. A concrete field as the last part
# of a lookup raises Django's ValueError without being loaded first. The last level of a lookup
# whose relation every instance has already is left at once: Django reads the relation of every
# instance there and drops the result. An optional `mode` replaces the fetch mode of the loaded
# objects. The ContentTypes of targets that a generic foreign key has cached are loaded before Django's
# code reads it on the way down.
# Ported from django/contrib/contenttypes/fields.py::GenericForeignKeyDescriptor.get_prefetch_querysets @ 6.1.3
# Changes: each `get_content_type` is `content_type_core` (one `Evaluate` on a cache miss, where
# Django queries) and `ret_val.extend(queryset)` an `Evaluate` per content type; the content types
# `gfk_key` looks up are loaded before the first assignment, and so are the ones of the loaded
# objects' models (ADR-0010 Decision 7).

from __future__ import annotations

from collections.abc import Collection, Sequence
from functools import partial
from typing import Any

from asyncopation._django import contenttypes, generic, prefetch
from asyncopation._django import query as dq
from asyncopation._django.fetch import is_generic_foreign_key
from asyncopation.engine.content_types import cache_target_types, content_type_core
from asyncopation.engine.deferred import load_keys_core
from asyncopation.engine.runner import Core, Evaluate, InScope

__all__ = ["prefetch_core"]


def prefetch_core(
    model_instances: Collection[Any],
    *related_lookups: Any,
    mode: Any = None,
    refuse_select_for_update: bool = False,
) -> Core[dict[str, list[Any]]]:
    """Populate the prefetched object caches of ``model_instances``; the objects each lookup path
    loaded, by path. ``mode`` is the fetch mode of the loaded objects; ``refuse_select_for_update``
    is ``afetch()``'s refusal of a base manager that selects for update, for the given lookups only."""
    # We need to be able to dynamically add to the list of prefetch_related lookups that we look up
    # (see below). So we need some book keeping to ensure we don't do duplicate work.
    done_queries: dict[str, list[Any]] = {}  # dictionary of things like 'foo__bar': [results]
    if not model_instances:
        return done_queries  # nothing to do

    auto_lookups: set[Any] = set()  # we add to this as we go through.
    followed_descriptors: set[Any] = set()  # recursion protection

    all_lookups = prefetch.normalize_prefetch_lookups(reversed(related_lookups))  # ty: ignore[invalid-argument-type] - the stubs want a Sequence, the function takes any iterable
    while all_lookups:
        lookup = all_lookups.pop()
        if lookup.prefetch_to in done_queries:
            if lookup.queryset is not None:
                raise ValueError(
                    f"'{lookup.prefetch_to}' lookup was already seen with a different queryset. "
                    "You may need to adjust the ordering of your lookups."
                )
            continue

        # Top level, the list of objects to decorate is the result cache from the primary QuerySet.
        # It won't be for deeper levels.
        obj_list = model_instances

        through_attrs = lookup.prefetch_through.split(prefetch.LOOKUP_SEP)
        for level, through_attr in enumerate(through_attrs):
            # Prepare main instances
            if not obj_list:
                break

            prefetch_to = lookup.get_current_prefetch_to(level)
            if prefetch_to in done_queries:
                # Skip any prefetching, and any object preparation
                obj_list = done_queries[prefetch_to]
                continue

            if not prefetch.prepare_objects(obj_list):
                break

            # Descend down tree

            # We assume that objects retrieved are homogeneous (which is the premise of
            # prefetch_related), so what applies to first object applies to all.
            first_obj = next(iter(obj_list))
            last = level == len(through_attrs) - 1
            to_attr = lookup.get_current_to_attr(level)[0]
            cached_before = prefetch.cached_names(obj_list, through_attr)
            yield from _before_get_prefetcher(
                obj_list, first_obj, through_attr, to_attr, lookup, last
            )
            prefetcher, descriptor, is_fetched = prefetch.find_prefetcher(
                first_obj, through_attr, to_attr, lookup
            )

            if last and prefetcher is None:
                # Last one, this *must* resolve to something that supports prefetching, otherwise
                # there is no point adding it and the developer asking for it has made a mistake.
                raise prefetch.unresolved(lookup)

            obj_to_fetch = None
            if prefetcher is not None:
                obj_to_fetch = [obj for obj in obj_list if not is_fetched(obj)]

            if obj_to_fetch:
                prefetch.refuse_unported(prefetcher, descriptor, lookup)
                obj_list, additional_lookups = yield from _one_level_core(
                    obj_to_fetch,
                    prefetcher,
                    descriptor,
                    lookup,
                    level,
                    is_fetched,
                    cached_before,
                    mode=mode,
                    # A lookup a base manager adds is evaluated as in `afetch()`'s one-path.
                    refuse_select_for_update=refuse_select_for_update
                    and lookup not in auto_lookups,
                )
                # We need to ensure we don't keep adding lookups from the same relationships to stop
                # infinite recursion. So, if we are already on an automatically added lookup, don't
                # add the new lookups from relationships we've seen already.
                if not (
                    prefetch_to in done_queries
                    and lookup in auto_lookups
                    and descriptor in followed_descriptors
                ):
                    done_queries[prefetch_to] = obj_list
                    new_lookups = prefetch.normalize_prefetch_lookups(
                        reversed(additional_lookups),  # ty: ignore[invalid-argument-type] - the stubs want a Sequence, the function takes any iterable
                        prefetch_to,
                    )
                    auto_lookups.update(new_lookups)
                    all_lookups.extend(new_lookups)
                followed_descriptors.add(descriptor)
            elif not last:
                # Either a singly related object that has already been fetched (e.g. via
                # select_related), or hopefully some other property that doesn't support prefetching
                # but needs to be traversed.
                yield from _cached_target_types(first_obj, through_attr, obj_list)
                obj_list = prefetch.related_values(obj_list, through_attr)
    return done_queries


def _cached_target_types(
    first_obj: Any, through_attr: str, obj_list: Collection[Any]
) -> Core[None]:
    """Cache the ContentTypes of the targets a generic foreign key has cached: reading it compares each
    target's type with the key, and looks that ContentType up (``DoesNotExist`` for a missing row)."""
    descriptor: Any = getattr(type(first_obj), through_attr, None)
    if not is_generic_foreign_key(descriptor):
        return
    field = descriptor.field
    for obj in obj_list:
        target = field.get_cached_value(obj, default=None)
        if target is not None:
            yield from content_type_core(
                contenttypes.for_model(target._state.db, type(target), field.for_concrete_model)
            )


def _before_get_prefetcher(
    obj_list: Collection[Any],
    first_obj: Any,
    through_attr: str,
    to_attr: str,
    lookup: Any,
    last: bool,
) -> Core[None]:
    """Load what ``get_prefetcher`` and the descent read on the instances: the value of a concrete
    field on the way to a deeper level, and what building a related manager looks up."""
    if prefetch.is_concrete_field(first_obj, through_attr):
        if last:
            raise prefetch.unresolved(lookup)
        attname = getattr(type(first_obj), through_attr).field.attname
        yield from load_keys_core(
            obj_list, lambda obj: None if attname in vars(obj) else attname, through_attr
        )
        return
    descriptor = getattr(type(first_obj), through_attr, None)
    if not prefetch.is_many_valued(descriptor):
        return
    unfetched = [obj for obj in obj_list if prefetch.lacks_value(obj, through_attr, to_attr)]
    wanted = [first_obj, *unfetched]
    yield from load_keys_core(wanted, prefetch.deferred_keys(descriptor), through_attr)
    yield from _relation_types_core(descriptor, [first_obj])


def _relation_types_core(
    descriptor: Any, instances: Sequence[Any], *, on_alias_of: Any = None
) -> Core[None]:
    """Cache the ContentTypes a generic relation looks up (:func:`_django.prefetch.relation_types`)."""
    while (
        load := prefetch.relation_types(descriptor, instances, on_alias_of=on_alias_of)
    ) is not None:
        yield from content_type_core(load)


def _one_level_core(
    instances: list[Any],
    prefetcher: Any,
    descriptor: Any,
    lookup: Any,
    level: int,
    is_fetched: Any,
    cached_before: dict[int, frozenset[str]],
    *,
    mode: Any,
    refuse_select_for_update: bool,
) -> Core[tuple[list[Any], list[Any]]]:
    """``prefetch_one_level``: the prefetched objects along with any additional prefetches that must
    be done due to prefetch_related lookups found from default managers."""
    name = lookup.prefetch_through
    yield from load_keys_core(instances, prefetch.deferred_keys(descriptor), name)
    querysets = prefetch.current_querysets(lookup, level)
    if is_generic_foreign_key(prefetcher):
        generic_level = prefetch.generic_level(prefetcher, instances, lookup, level, is_fetched)
        related = yield from _generic_level_core(
            generic_level, querysets, name, mode or generic_level.mode, refuse_select_for_update
        )
        return related, []

    yield from _relation_types_core(descriptor, instances, on_alias_of=instances[0])
    instance_keys = prefetch.instance_keys(descriptor, instances)
    prepared = prefetch.prepare_relation(prefetcher, descriptor, instances, querysets)
    if isinstance(prepared, prefetch.ManyPrepared):
        prepared = yield from _filter_many_core(prepared)
    if refuse_select_for_update:
        prefetch.refuse_select_for_update(prepared.queryset, name)
    ready = prefetch.prepare_level(
        prepared, instance_keys, instances, lookup, level, is_fetched, cached_before
    )
    if mode is not None:
        dq.set_fetch_mode(ready.queryset, mode)  # the level's own fresh QuerySet

    if prepared.evaluated_with_lookups:
        all_related_objects = yield Evaluate(ready.queryset)
        additional_lookups = prefetch.take_lookups(ready.queryset)
    else:
        additional_lookups = prefetch.take_lookups(ready.queryset)
        all_related_objects = yield Evaluate(ready.queryset)

    keys = prepared.connection_keys
    if keys is not None:
        rel_keys = yield InScope(keys.alias, partial(keys.of_related, all_related_objects))
    else:
        yield from load_keys_core(all_related_objects, prefetch.related_deferred(prepared), name)
        rel_keys = [prepared.rel_obj_attr(rel_obj) for rel_obj in all_related_objects]
    # The assignment builds every instance's manager, each looking its ContentType up.
    yield from _relation_types_core(descriptor, instances)
    return prefetch.assign_level(ready, all_related_objects, rel_keys), additional_lookups


def _filter_many_core(many: prefetch.ManyPrepared) -> Core[prefetch.Prepared]:
    """``_filter_prefetch_queryset`` and what follows it in ``get_prefetch_querysets``."""
    if many.is_sliced:
        queryset = yield InScope(many.filter_alias, lambda wrapper: prefetch.filter_many(many))
    else:
        queryset = prefetch.filter_many(many)
    if not many.is_many_to_many:
        return prefetch.finish_reverse_many(many, queryset)
    alias = queryset.db
    return (yield InScope(alias, partial(prefetch.finish_many_to_many, many, queryset, alias)))


def _generic_level_core(
    level: prefetch.GenericLevel,
    querysets: list[Any] | None,
    name: str,
    mode: Any,
    refuse_select_for_update: bool,
) -> Core[list[Any]]:
    """``GenericForeignKeyDescriptor.get_prefetch_querysets``' loops over the given QuerySets and the
    content types, then the assignment; nothing is assigned before the last statement."""
    for_concrete_model = level.field.for_concrete_model
    custom_queryset_dict: dict[Any, Any] = {}
    for queryset in querysets or ():
        found = contenttypes.for_model(queryset.db, queryset.query.model, for_concrete_model)
        ct_id = (yield from content_type_core(found)).pk
        if ct_id in custom_queryset_dict:
            raise ValueError("Only one queryset is allowed for each content type.")
        custom_queryset_dict[ct_id] = queryset

    all_related_objects: list[Any] = []
    for group in level.groups:
        if group.ct_id in custom_queryset_dict:
            # Return values from the custom queryset, if provided.
            queryset = custom_queryset_dict[group.ct_id].filter(pk__in=group.fkeys)
        else:
            ct = yield from content_type_core(contenttypes.by_id(group.using, group.ct_id))
            queryset = generic.target_queryset(ct, group)
        if refuse_select_for_update:
            prefetch.refuse_select_for_update(queryset, name)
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
    yield from cache_target_types(all_related_objects, for_concrete_model)
    rel_keys = [generic.target_key(rel_obj) for rel_obj in all_related_objects]
    return prefetch.assign_level(level.matched(match_keys), all_related_objects, rel_keys)

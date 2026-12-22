"""The pure halves of Django's single-level prefetch (ADR-0010 Decisions 5, 6 and 8; ADR-0007 D5).

``prefetch_related_objects(instances, name)`` for one plain lookup and ``prefetch_one_level`` for
``single=True`` are split at their one I/O call, ``list(rel_qs)``: :func:`prepare_level` is
everything before it (the preparation loop, ``get_prefetcher``, the second ``is_fetched`` filter
and the prefetcher's ``get_prefetch_querysets``), :func:`assign_level` everything after it. The
generator that yields the evaluation lives in ``asyncopation.engine.prefetch_level``.

No awaits, and no I/O on the paths it accepts: the forward foreign key and one-to-one (MTI parent
link included) and the reverse one-to-one, whose ``get_prefetch_querysets`` are ported split right
before they evaluate their QuerySet (``for rel_obj in queryset``): the part before builds the
QuerySet, the loop after it (the reverse cache of each loaded object) is the level's
``after_evaluation``, run first by :func:`assign_level`. They read the instances' key attnames, so
instances where one is deferred are refused first (``afetch()`` loads them beforehand, ADR-0010
Decision 2, so it never reaches the refusal), and a deferred concrete field named as the lookup is refused with Django's own
``ValueError`` without being loaded. A generic foreign key is prepared up to its grouping by content
type (:class:`GenericLevel`): its QuerySets need the ContentTypes, which the generator loads. The
many-valued relations (#17), a descriptor subclass that overrides a method this port replaces and a ``_base_manager`` whose
QuerySet selects for update (ADR-0010 Decision 2) are refused before any I/O. Other attributes named as the lookup are read with ``getattr`` as Django's
``get_prefetcher`` reads them: a related manager is built (no I/O), a property runs user code. The
Django functions called as they are are pinned by their AST (tests/support/ported_drift.py
``REUSED``).
"""

# Ported from django/db/models/query.py::prefetch_related_objects, prefetch_one_level @ 6.1.3
# Changes: one plain lookup (a name, no `Prefetch`), one level: the lookup loop, `done_queries`,
# auto lookups and the descent to deeper levels are #17's. The `else` branch of an already fetched
# level is not ported: at the last level its list is discarded. `list(rel_qs)` is the caller's
# (an `Evaluate` request); `prefetch_one_level` is split around it. A QuerySet with its own
# `prefetch_related` lookups, a `single=False` prefetcher and a prefetcher other than a forward
# foreign key / one-to-one, a reverse one-to-one or a generic foreign key (whose
# `get_prefetch_querysets` is ported in `_django/generic.py`) raise NotImplementedError before any
# I/O, and so
# do a prefetcher whose class overrides a ported method (`refuse_overrides`), a QuerySet that
# selects for update and instances whose key attname is deferred (`afetch()` loads it first, so
# only #17's eager prefetch can reach that refusal); the preparation loop is `prepare_objects`,
# which `afetch()` also runs before a peer's nested key load; a deferred concrete field named as
# the lookup raises Django's ValueError without being loaded (Django loads it, then raises).
# Assignment skips an instance whose relation was cached, or whose key changed, while the evaluation
# was awaited (ADR-0010 Decision 8): it is never overwritten, and a re-keyed one is left uncached
# instead of getting `None` for a new key the batch did not fetch; one whose key attname was deferred
# again is left uncached without reading it. Branches only #17 reaches (`single=False`, `to_attr`, a descriptor cache name) are
# kept for structure and untested until then.
# Ported from django/db/models/fields/related_descriptors.py::ForwardManyToOneDescriptor.get_prefetch_querysets, ReverseOneToOneDescriptor.get_prefetch_querysets @ 6.1.3
# Changes: split before `for rel_obj in queryset` (Django evaluates there, for a one-to-one): the
# QuerySet is returned unevaluated with the loop as `after_evaluation(rel_objs)`, which
# `assign_level` runs on the evaluated objects before the assignment, as Django runs it before
# `prefetch_one_level` assigns. The loop sets the reverse cache of every loaded object, also of one
# whose instance the assignment then skips (Decision 8): that object is dropped, so its
# back-pointer reaches nothing. The plain foreign key goes through the same port (its loop does not
# run). The `querysets` branch (a `Prefetch` queryset) is #17's, kept for structure.

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from django.core import exceptions
from django.db.models.constants import LOOKUP_SEP
from django.db.models.expressions import ColPairs  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.fields.related_descriptors import (
    ForwardManyToOneDescriptor,
    ReverseOneToOneDescriptor,
)
from django.db.models.fields.tuple_lookups import TupleIn  # ty: ignore[import-not-found] - missing from django-types
from django.db.models.query import get_prefetcher, normalize_prefetch_lookups  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.query_utils import DeferredAttribute

from asyncopation._django import generic
from asyncopation._django.fetch import (
    DEFERRED,
    deferred_key,
    deferred_read,
    generic_key,
    is_generic_foreign_key,
    key_fields,
    refuse_overrides,
)
from asyncopation._django.query import has_prefetch, select_for_update

__all__ = [
    "GenericLevel",
    "Level",
    "assign_level",
    "prepare_level",
    "prepare_objects",
    "refuse_queryset",
]


@dataclass(frozen=True, slots=True)
class Level:
    """One prepared level: the instances to fill, the QuerySet to evaluate for them and what
    ``get_prefetch_querysets`` returned with it."""

    instances: list[Any]
    keys: list[Any]  # `read_key(obj)` of each instance when the QuerySet was built
    # What the query is built from: `instance_attr(obj)`, or DEFERRED (never loading an attname)
    read_key: Callable[[Any], Any]
    queryset: Any
    rel_obj_attr: Callable[[Any], Any]
    match_keys: list[Any]  # the key each instance's related object is looked up by
    single: bool
    cache_name: str
    is_descriptor: bool
    lookup: Any
    level: int
    is_fetched: Callable[[Any], bool]
    # The rest of `get_prefetch_querysets` after its evaluation (the loaded objects' reverse cache).
    after_evaluation: Callable[[list[Any]], None]


@dataclass(frozen=True, slots=True)
class GenericLevel:
    """One prepared level of a generic foreign key: a QuerySet per content type, built once its
    ContentType is known (``engine.prefetch_level`` turns it into a :class:`Level`)."""

    instances: list[Any]
    keys: list[Any]
    read_key: Callable[[Any], Any]
    aliases: list[str | None]  # `obj._state.db` of each instance: the alias `gfk_key` looks up on
    groups: list[generic.Group]
    field: Any  # the GenericForeignKey
    mode: Any  # the first instance's fetch mode, Django's for every loaded object
    lookup: Any
    level: int
    is_fetched: Callable[[Any], bool]

    def matched(self, match_keys: list[Any]) -> Level:
        """The :class:`Level` ``assign_level`` fills, once every content type is known."""
        return Level(
            instances=self.instances,
            keys=self.keys,
            read_key=self.read_key,
            queryset=None,  # evaluated already, one per content type
            rel_obj_attr=generic.target_key,
            match_keys=match_keys,
            single=True,
            cache_name=self.field.name,
            is_descriptor=False,
            lookup=self.lookup,
            level=self.level,
            is_fetched=self.is_fetched,
            after_evaluation=lambda rel_objs: None,
        )


def _refuse_unsupported(prefetcher: Any, lookup: Any, instances: list[Any]) -> None:
    """Only the single-valued relations whose ``get_prefetch_querysets`` is ported here are
    supported (ADR-0010 Decision 6): a forward foreign key or one-to-one, a reverse one-to-one and
    a generic foreign key.
    Their QuerySet is built from the instances' key attnames, which must be loaded (a deferred one
    would be fetched through the instance's fetch mode). ``afetch()`` loads them before it starts the
    core (ADR-0010 Decision 2), so this refusal is a backstop it cannot reach; #17 decides it for
    the eager prefetch."""
    if not (
        isinstance(prefetcher, ForwardManyToOneDescriptor | ReverseOneToOneDescriptor)
        or is_generic_foreign_key(prefetcher)
    ):
        raise NotImplementedError(
            f"asyncopation cannot prefetch {lookup.prefetch_through!r} yet: only a forward foreign"
            " key or one-to-one, a reverse one-to-one and a generic foreign key are supported"
            " (issue #17)"
        )
    refuse_overrides(prefetcher)
    # The attname `instance_attr` reads (`get_instance_value_for_fields`' rule: an MTI parent's pk is
    # read as `instance.pk`, the loaded link), the same rule `afetch()`'s nested loads follow.
    deferred = [
        a for instance in instances if (a := deferred_key(prefetcher, instance)) is not None
    ]
    if deferred:
        raise NotImplementedError(
            f"asyncopation cannot prefetch {lookup.prefetch_through!r} of instances whose"
            f" {deferred[0]!r} is deferred: load it first (await afetch(instance, {deferred[0]!r}))"
        )


def _does_not_resolve(lookup: Any) -> ValueError:
    return ValueError(
        f"'{lookup.prefetch_through}' does not resolve to an item that supports prefetching"
        " - this is an invalid parameter to prefetch_related()."
    )


def prepare_objects(obj_list: Sequence[Any]) -> bool:
    """The preparation loop of ``prefetch_related_objects``: an empty ``_prefetched_objects_cache``
    on every instance that has none; False when ``prefetch_related_objects`` quits (no model
    instances). ``afetch()`` runs it before a peer's nested key load too (ADR-0010 Decision 2), where
    Django's prefetch has run it before ``get_prefetch_querysets`` reads the keys."""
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
                return False
    return True


def refuse_queryset(rel_qs: Any, lookup_name: str) -> None:
    """The two base managers a level cannot evaluate through, before any I/O of its QuerySet."""
    # A base manager that selects for update: `afetch()`'s one-path cannot run its `get()` (it
    # reads the alias's features), so neither path supports it, whatever the number of live peers.
    if select_for_update(rel_qs):
        raise NotImplementedError(
            f"asyncopation cannot prefetch {lookup_name!r} through a base manager whose QuerySet"
            " selects for update (select_for_update()): not supported"
        )
    # Django merges a manager's own prefetch_related lookups into the next levels (#17).
    if has_prefetch(rel_qs):
        raise NotImplementedError(
            "asyncopation cannot prefetch through a manager whose QuerySet has its own"
            " prefetch_related lookups yet (issue #17)"
        )


def prepare_level(model_instances: Sequence[Any], lookup_name: str) -> Level | GenericLevel | None:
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

    if not prepare_objects(obj_list):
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
    if is_generic_foreign_key(prefetcher):
        return GenericLevel(
            instances=obj_to_fetch,
            keys=[generic_key(prefetcher, obj) for obj in obj_to_fetch],
            read_key=lambda obj: generic_key(prefetcher, obj),
            aliases=[obj._state.db for obj in obj_to_fetch],
            groups=generic.group_instances(prefetcher, obj_to_fetch),
            field=prefetcher.field,
            mode=obj_to_fetch[0]._state.fetch_mode,
            lookup=lookup,
            level=level,
            is_fetched=is_fetched,
        )
    get_prefetch_querysets = (
        _reverse_prefetch_querysets
        if isinstance(prefetcher, ReverseOneToOneDescriptor)
        else _forward_prefetch_querysets
    )
    (
        (
            rel_qs,
            rel_obj_attr,
            instance_attr,
            single,
            cache_name,
            is_descriptor,
        ),
        after_evaluation,
    ) = get_prefetch_querysets(prefetcher, obj_to_fetch, lookup.get_current_querysets(level))
    refuse_queryset(rel_qs, lookup_name)
    if not single:  # a many-valued prefetcher: #17 (unreachable past the plain-FK check)
        raise NotImplementedError(
            f"asyncopation cannot prefetch the many-valued {lookup_name!r} yet (issue #17)"
        )
    keys = [instance_attr(obj) for obj in obj_to_fetch]
    fields = key_fields(prefetcher)
    return Level(
        instances=obj_to_fetch,
        keys=keys,
        read_key=lambda obj: (
            DEFERRED if deferred_read(fields, obj) is not None else instance_attr(obj)
        ),
        queryset=rel_qs,
        rel_obj_attr=rel_obj_attr,
        match_keys=keys,
        single=single,
        cache_name=cache_name,
        is_descriptor=is_descriptor,
        lookup=lookup,
        level=level,
        is_fetched=is_fetched,
        after_evaluation=after_evaluation,
    )


def _forward_prefetch_querysets(
    self: Any, instances: list[Any], querysets: Any = None
) -> tuple[tuple[Any, ...], Callable[[list[Any]], None]]:
    """``ForwardManyToOneDescriptor.get_prefetch_querysets`` up to its evaluation, and the loop
    after it."""
    _cloning_disabled = False
    if querysets:
        if len(querysets) != 1:
            raise ValueError(
                "querysets argument of get_prefetch_querysets() should have a length of 1."
            )
        queryset = querysets[0]
        queryset._add_hints(instance=instances[0])
    else:
        _cloning_disabled = True
        queryset = self.get_queryset(instance=instances[0])._disable_cloning()

    rel_obj_attr = self.field.get_foreign_related_value
    instance_attr = self.field.get_local_related_value
    instances_dict = {instance_attr(inst): inst for inst in instances}
    remote_field = self.field.remote_field
    related_fields = [
        queryset.query.resolve_ref(field.name).target for field in self.field.foreign_related_fields
    ]
    queryset = queryset.filter(
        TupleIn(
            ColPairs(
                queryset.model._meta.db_table,
                related_fields,
                related_fields,
                self.field,
            ),
            list(instances_dict),
        )
    )
    # There can be only one object prefetched for each instance so clear ordering if the query
    # allows it without side effects.
    queryset.query.clear_ordering()
    # Restore subsequent cloning operations.
    if _cloning_disabled:
        queryset._enable_cloning()

    def after_evaluation(rel_objs: list[Any]) -> None:
        # Since we're going to assign directly in the cache, we must manage the reverse relation
        # cache manually.
        if not remote_field.multiple:
            for rel_obj in rel_objs:
                instance = instances_dict[rel_obj_attr(rel_obj)]
                remote_field.set_cached_value(rel_obj, instance)

    return (
        queryset,
        rel_obj_attr,
        instance_attr,
        True,
        self.field.cache_name,
        False,
    ), after_evaluation


def _reverse_prefetch_querysets(
    self: Any, instances: list[Any], querysets: Any = None
) -> tuple[tuple[Any, ...], Callable[[list[Any]], None]]:
    """``ReverseOneToOneDescriptor.get_prefetch_querysets`` up to its evaluation, and the loop
    after it."""
    _cloning_disabled = False
    if querysets:
        if len(querysets) != 1:
            raise ValueError(
                "querysets argument of get_prefetch_querysets() should have a length of 1."
            )
        queryset = querysets[0]
        queryset._add_hints(instance=instances[0])
    else:
        _cloning_disabled = True
        queryset = self.get_queryset(instance=instances[0])._disable_cloning()

    rel_obj_attr = self.related.field.get_local_related_value
    instance_attr = self.related.field.get_foreign_related_value
    instances_dict = {instance_attr(inst): inst for inst in instances}
    query = {f"{self.related.field.name}__in": instances}
    queryset = queryset.filter(**query)
    # There can be only one object prefetched for each instance so clear ordering if the query
    # allows it without side effects.
    queryset.query.clear_ordering()
    # Restore subsequent cloning operations.
    if _cloning_disabled:
        queryset._enable_cloning()

    def after_evaluation(rel_objs: list[Any]) -> None:
        # Since we're going to assign directly in the cache, we must manage the reverse relation
        # cache manually.
        for rel_obj in rel_objs:
            instance = instances_dict[rel_obj_attr(rel_obj)]
            self.related.field.set_cached_value(rel_obj, instance)

    return (
        queryset,
        rel_obj_attr,
        instance_attr,
        True,
        self.related.cache_name,
        False,
    ), after_evaluation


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
    level.after_evaluation(all_related_objects)  # the end of `get_prefetch_querysets`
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

    for obj, key, instance_attr_val in zip(
        level.instances, level.keys, level.match_keys, strict=True
    ):
        # Cached, re-keyed or its key deferred again (`del obj.<attname>`, which Django's getter would
        # load through the instance's mode) during the await: leave it (ADR-0010 Decision 8).
        if level.is_fetched(obj) or level.read_key(obj) != key:
            continue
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

"""The pure halves of Django's ``prefetch_related_objects`` (ADR-0010 Decisions 5, 6 and 8; ADR-0007
D5), for ``prefetch_related`` and the many-path of the relation fetchers ``afetch()`` ports.

Django's prefetch runs a query wherever its ``get_prefetch_querysets`` or ``prefetch_one_level``
evaluates a QuerySet, wherever a deferred key is read, wherever a ContentType is not cached, and
(on MySQL) wherever a database feature that depends on the server is read. Everything between those
points is here: the generators that yield the requests live in ``asyncopation.engine.prefetch``.

- :func:`prepare_objects` and :func:`related_values` are the parts of the lookup loop that touch the
  instances;
- :func:`deferred_keys` says which attname of an instance Django would load, so it is loaded first;
- :func:`prepare_relation` is the relation's ``get_prefetch_querysets`` before its evaluation, as a
  :class:`Prepared`; a many-valued one is filtered in two steps (:class:`ManyPrepared`), because
  the filter of a sliced QuerySet compiles its ordering;
- :func:`instance_keys` and :func:`prepare_level` add what ``prefetch_one_level`` does before
  ``list(rel_qs)``, :func:`take_lookups` its handling of the QuerySet's own lookups;
  :func:`assign_level` is everything after it.

No awaits, and no I/O on the paths it accepts. The Django functions called as they are are pinned by
their AST (tests/support/ported_drift.py ``REUSED``). A prefetcher Django does not define (a class with its
own ``get_prefetch_querysets``) and a descriptor subclass that overrides a method this port replaces
are refused before any I/O: their code may run queries this module cannot see.
"""

# Ported from django/db/models/query.py::prefetch_related_objects, prefetch_one_level @ 6.1.3
# Changes: the lookup loop is `engine.prefetch.prefetch_core`; its two inner loops are
# `prepare_objects` and `related_values`. `prefetch_one_level` is split at `list(rel_qs)` (an
# `Evaluate` request): `prepare_level` before it, `assign_level` after it, with the match values of
# the instances computed before the evaluation (Decision 8's re-check compares them) and those of
# the related objects given (a many-to-many converts both with the connection's features).
# Assignment skips an instance whose relation was cached, or whose key changed, while the evaluation
# was awaited (ADR-0010 Decision 8): it is never overwritten, and a re-keyed one is left uncached
# instead of getting `None` for a new key the batch did not fetch; one whose key attname was deferred
# again is left uncached without reading it. When another task filled some instances meanwhile, the
# next level descends to what the instances hold, not to the objects loaded here and dropped.
# Ported from django/db/models/fields/related_descriptors.py::ForwardManyToOneDescriptor.get_prefetch_querysets, ReverseOneToOneDescriptor.get_prefetch_querysets @ 6.1.3
# Changes: split before `for rel_obj in queryset` (Django evaluates there, for a one-to-one): the
# QuerySet is returned unevaluated with the loop as `after_evaluation(rel_objs, rel_keys)`, which
# `assign_level` runs on the evaluated objects before the assignment, as Django runs it before
# `prefetch_one_level` assigns. The loop sets the reverse cache of every loaded object, also of one
# whose instance the assignment then skips (Decision 8): that object is dropped, so its
# back-pointer reaches nothing. The filter is `KeyIn`: Django's `TupleIn`, compiled without an
# expression per key (#117). Such an evaluation runs the QuerySet's own `prefetch_related`
# lookups before the loop, as Django's does (`evaluated_with_lookups`; the reverse foreign key's
# too): they load objects of their own. The lookups are then handed to the caller's run as well, as in
# Django, where they find those objects done, unless a back pointer replaced one. The plain foreign key goes through the same port (its loop does not
# run).
# Ported from django/db/models/fields/related_descriptors.py::create_reverse_many_to_one_manager.RelatedManager.get_prefetch_querysets, create_forward_many_to_many_manager.ManyRelatedManager.get_prefetch_querysets @ 6.1.3
# Changes: `super().get_queryset()` is spelled out for a function outside the class; the reverse
# foreign key's loop over the QuerySet is `after_evaluation`; `_filter_prefetch_queryset` is the
# caller's step (inside `compile_scope` for a sliced QuerySet, whose ordering it compiles); the
# many-to-many's two match callables take the connection (Django reads `connections[queryset.db]`,
# whose features ask the server on MySQL).
# Ported from django/contrib/contenttypes/fields.py::create_generic_related_manager.GenericRelatedObjectManager.get_prefetch_querysets @ 6.1.3
# Changes: every ContentType it looks up is cached first by the caller (`relation_types`); the
# instances' match values are computed with the QuerySet, so none is looked up after the evaluation.

from __future__ import annotations

import copy
import itertools
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from typing import Any

from django.core import exceptions
from django.db import DEFAULT_DB_ALIAS, models
from django.db.models import QuerySet
from django.db.models.constants import LOOKUP_SEP
from django.db.models.expressions import Col, ColPairs  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.fields.related import ForeignObject
from django.db.models.fields.related_descriptors import (
    ForwardManyToOneDescriptor,
    ManyToManyDescriptor,
    ReverseManyToOneDescriptor,
    ReverseOneToOneDescriptor,
    _filter_prefetch_queryset,  # ty: ignore[missing-module-member] - missing from django-types
)
from django.db.models.query import get_prefetcher, normalize_prefetch_lookups  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.query_utils import DeferredAttribute

from asyncopation._django import contenttypes, generic
from asyncopation._django.fetch import (
    DEFERRED,
    deferred_key,
    deferred_read,
    generic_key,
    is_generic_foreign_key,
    is_generic_relation,
    key_fields,
    refuse_overrides,
)
from asyncopation._django.lookups import KeyIn
from asyncopation._django.query import select_for_update
from asyncopation._django.release import AFTER_6_1

__all__ = [
    "LOOKUP_SEP",
    "GenericLevel",
    "Level",
    "ManyPrepared",
    "Prepared",
    "assign_level",
    "cached_names",
    "current_querysets",
    "deferred_keys",
    "filter_many",
    "find_prefetcher",
    "finish_many_to_many",
    "finish_reverse_many",
    "generic_level",
    "instance_keys",
    "is_concrete_field",
    "is_many_valued",
    "lacks_value",
    "normalize_prefetch_lookups",
    "prepare_level",
    "prepare_objects",
    "prepare_relation",
    "refuse_select_for_update",
    "refuse_unported",
    "related_deferred",
    "related_values",
    "relation_types",
    "take_lookups",
    "unresolved",
]


def _nothing_after(rel_objs: list[Any], rel_keys: list[Any]) -> None:
    """The ``after_evaluation`` of a relation whose loaded objects need nothing."""


@dataclass(frozen=True, slots=True)
class ConnectionKeys:
    """The match values of a many-to-many: both sides go through ``get_db_prep_value`` with the
    connection of ``alias``, whose features decide how a UUID is written."""

    alias: str
    fk: Any  # the through model's foreign key to the instances

    def of_instances(self, instances: Iterable[Any], connection: Any) -> list[Any]:
        return [
            tuple(
                f.get_db_prep_value(getattr(inst, f.attname), connection)
                for f in self.fk.foreign_related_fields
            )
            for inst in instances
        ]

    def of_related(self, rel_objs: Iterable[Any], connection: Any) -> list[Any]:
        return [
            tuple(
                f.get_db_prep_value(
                    getattr(result, f"_prefetch_related_val_{f.attname}"), connection
                )
                for f in self.fk.local_related_fields
            )
            for result in rel_objs
        ]


@dataclass(frozen=True, slots=True)
class Prepared:
    """What ``get_prefetch_querysets`` returned, with its QuerySet not evaluated."""

    queryset: Any
    rel_obj_attr: Callable[[Any], Any]
    instance_attr: Callable[[Any], Any]
    single: bool
    cache_name: str
    # The fields `rel_obj_attr` reads on a loaded object: a `Prefetch` queryset may defer them.
    related_fields: tuple[Any, ...] = ()
    # The rest of `get_prefetch_querysets` after its evaluation (the loaded objects' reverse cache).
    after_evaluation: Callable[[list[Any], list[Any]], None] = _nothing_after
    # Django iterates the QuerySet inside `get_prefetch_querysets` (to set that reverse cache), so its
    # own `prefetch_related` lookups run first, as any evaluation runs them; the other relations take
    # them over as additional lookups before the evaluation.
    evaluated_with_lookups: bool = False
    # Set for a many-to-many, whose match values need the connection: the instances' ones, and how to
    # compute the loaded objects' ones (both callables above are unused).
    match_keys: list[Any] | None = None
    connection_keys: ConnectionKeys | None = None


@dataclass(frozen=True, slots=True)
class ManyPrepared:
    """A many-valued ``get_prefetch_querysets`` up to ``_filter_prefetch_queryset``."""

    descriptor: Any
    manager: Any
    instances: list[Any]
    queryset: Any
    field_name: str  # the lookup `_filter_prefetch_queryset` filters on
    cloning_disabled: bool

    @property
    def is_many_to_many(self) -> bool:
        return isinstance(self.descriptor, ManyToManyDescriptor)

    @property
    def is_sliced(self) -> bool:
        """Whether the filter compiles the QuerySet's ordering (into a window function)."""
        return self.queryset.query.is_sliced

    @property
    def filter_alias(self) -> str:
        """The connection ``_filter_prefetch_queryset`` reads."""
        return self.queryset._db or DEFAULT_DB_ALIAS


@dataclass(frozen=True, slots=True)
class Level:
    """One prepared level: the instances to fill, the QuerySet to evaluate for them and what
    ``get_prefetch_querysets`` returned with it."""

    instances: list[Any]
    keys: list[Any]  # `read_key(obj)` of each instance when the QuerySet was built
    # What the query is built from, or DEFERRED (never loading an attname)
    read_key: Callable[[Any], Any]
    prepared: Prepared
    match_keys: list[Any]  # the value each instance's related objects are looked up by
    lookup: Any
    level: int
    is_fetched: Callable[[Any], bool]

    @property
    def queryset(self) -> Any:
        return self.prepared.queryset


@dataclass(frozen=True, slots=True)
class GenericLevel:
    """One prepared level of a generic foreign key: a QuerySet per content type, built once its
    ContentType is known (``engine.prefetch`` turns it into a :class:`Level`)."""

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
            prepared=Prepared(
                queryset=None,  # evaluated already, one per content type
                rel_obj_attr=generic.target_key,
                instance_attr=self.read_key,
                single=True,
                cache_name=self.field.name,
            ),
            match_keys=match_keys,
            lookup=self.lookup,
            level=self.level,
            is_fetched=self.is_fetched,
        )


# -- the lookup loop ---------------------------------------------------------------------------


def prepare_objects(obj_list: Collection[Any]) -> bool:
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


def related_values(obj_list: Collection[Any], through_attr: str) -> list[Any]:
    """The descent of ``prefetch_related_objects`` through a level that needs no query: the values
    of ``through_attr`` on every object, prefetched lists flattened, empty and missing ones left
    out."""
    # We replace the current list of parent objects with the list of related objects, filtering out
    # empty or missing values so that we can continue with nullable or reverse relations.
    new_obj_list: list[Any] = []
    for obj in obj_list:
        if through_attr in getattr(obj, "_prefetched_objects_cache", ()):
            # If related objects have been prefetched, use the cache rather than the object's
            # through_attr.
            new_obj = list(obj._prefetched_objects_cache.get(through_attr))
        else:
            try:
                new_obj = getattr(obj, through_attr)
            except exceptions.ObjectDoesNotExist:
                continue
        if new_obj is None:
            continue
        # We special-case `list` rather than something more generic like `Iterable` because we don't
        # want to accidentally match user models that define __iter__.
        if isinstance(new_obj, list):
            new_obj_list.extend(new_obj)
        else:
            new_obj_list.append(new_obj)
    return new_obj_list


def is_concrete_field(instance: Any, name: str) -> bool:
    """Whether ``name`` is a field of ``instance``'s class: ``get_prefetcher`` reads its value (and
    loads a deferred one), and no field value supports prefetching."""
    return isinstance(getattr(type(instance), name, None), DeferredAttribute)


def is_many_valued(descriptor: Any) -> bool:
    """Whether ``get_prefetcher`` builds the related manager of ``descriptor``."""
    return isinstance(descriptor, ReverseManyToOneDescriptor)


def unresolved(lookup: Any) -> ValueError:
    """The last part of a lookup must resolve to something that supports prefetching."""
    return ValueError(
        f"'{lookup.prefetch_through}' does not resolve to an item that supports prefetching"
        " - this is an invalid parameter to prefetch_related()."
    )


def lacks_value(instance: Any, through_attr: str, to_attr: str) -> bool:
    """Whether the prefetch of a many-valued ``through_attr`` into ``to_attr`` still has to fill
    ``instance``: ``get_prefetcher``'s ``is_fetched``, readable before the manager is built."""
    if to_attr == through_attr:
        return through_attr not in instance._prefetched_objects_cache
    return to_attr not in vars(instance)


def find_prefetcher(first_obj: Any, through_attr: str, to_attr: str, lookup: Any) -> Any:
    """``get_prefetcher`` and its two checks that need no level: ``(prefetcher, descriptor,
    is_fetched)``; ``AttributeError`` for a name the object does not have."""
    # django-types declares the fourth item a bool; it is the `is_fetched(instance)` callable.
    found: Any = get_prefetcher(first_obj, through_attr, to_attr)
    prefetcher, descriptor, attr_found, is_fetched = found
    if not attr_found:
        raise AttributeError(
            f"Cannot find '{through_attr}' on {first_obj.__class__.__name__} object,"
            f" '{lookup.prefetch_through}' is an invalid parameter to prefetch_related()"
        )
    return prefetcher, descriptor, is_fetched


def _unwrap(queryset: Any) -> Any:
    """The Django QuerySet of a ``Prefetch`` given an ``aq()`` / ``aobjects`` one (its public
    ``queryset`` property, which no Django QuerySet has)."""
    wrapped = getattr(queryset, "queryset", None)
    return wrapped if isinstance(wrapped, QuerySet) else queryset


def current_querysets(lookup: Any, level: int) -> list[Any] | None:
    """``lookup.get_current_querysets(level)``, ``aq()`` wrappers unwrapped."""
    querysets = lookup.get_current_querysets(level)
    return None if querysets is None else [_unwrap(queryset) for queryset in querysets]


# -- what must be loaded before Django's code reads it -------------------------------------------


def deferred_keys(descriptor: Any) -> Callable[[Any], str | None]:
    """For a relation descriptor: a function naming the first attname its prefetch reads on an
    instance that is deferred there, or None."""
    return lambda instance: deferred_key(descriptor, instance)


def related_deferred(prepared: Prepared) -> Callable[[Any], str | None]:
    """The same for the loaded objects of a level: the first deferred attname their match value is
    read from (a ``Prefetch`` queryset with ``only()`` may defer the foreign key)."""
    return lambda rel_obj: deferred_read(prepared.related_fields, rel_obj)


def relation_types(
    descriptor: Any, instances: Iterable[Any], *, on_alias_of: Any = None
) -> contenttypes.LoadContentType | None:
    """The next ContentType lookup a generic relation would run synchronously, or None when every one
    is cached (always, for another relation). The manager of each instance looks its model up on the
    instance's alias; ``get_prefetch_querysets`` looks every instance's up on the first one's
    (``on_alias_of``)."""
    if not is_generic_relation(descriptor):
        return None
    for_concrete_model = descriptor.rel.field.for_concrete_model
    wanted = dict.fromkeys(
        ((obj if on_alias_of is None else on_alias_of)._state.db, type(obj)) for obj in instances
    )
    for alias, model in wanted:
        found = contenttypes.for_model(alias, model, for_concrete_model)
        if isinstance(found, contenttypes.LoadContentType):
            return found
    return None


# -- prefetch_one_level, up to its evaluation ----------------------------------------------------


def refuse_unported(prefetcher: Any, descriptor: Any, lookup: Any) -> None:
    """Refuse a prefetcher whose ``get_prefetch_querysets`` is not Django's own (ADR-0010 Decision
    6): calling it could run a query on the event loop."""
    if not isinstance(
        descriptor,
        ForwardManyToOneDescriptor | ReverseOneToOneDescriptor | ReverseManyToOneDescriptor,
    ) and not is_generic_foreign_key(descriptor):
        raise NotImplementedError(
            f"asyncopation cannot prefetch {lookup.prefetch_through!r}: {type(prefetcher).__name__}"
            " has its own get_prefetch_querysets(), which may run queries synchronously"
        )
    refuse_overrides(descriptor)


def refuse_select_for_update(queryset: Any, lookup_name: str) -> None:
    """``afetch()``'s one-path cannot run the ``get()`` of a base manager that selects for update (it
    reads the alias's features), so its many-path refuses it too, whatever the number of live
    peers."""
    if select_for_update(queryset):
        raise NotImplementedError(
            f"asyncopation cannot prefetch {lookup_name!r} through a base manager whose QuerySet"
            " selects for update (select_for_update()): not supported"
        )


def prepare_relation(
    prefetcher: Any, descriptor: Any, instances: list[Any], querysets: Any
) -> Prepared | ManyPrepared:
    """``prefetcher.get_prefetch_querysets(instances, querysets)`` up to its evaluation (a
    many-valued one up to its filter)."""
    if isinstance(prefetcher, ReverseOneToOneDescriptor):
        return _reverse_prefetch_querysets(prefetcher, instances, querysets)
    if isinstance(prefetcher, ForwardManyToOneDescriptor):
        return _forward_prefetch_querysets(prefetcher, instances, querysets)
    if is_generic_relation(descriptor):
        return _generic_relation_prefetch_querysets(prefetcher, instances, querysets)
    return _many_queryset(prefetcher, descriptor, instances, querysets)


def generic_level(
    prefetcher: Any,
    instances: list[Any],
    lookup: Any,
    level: int,
    is_fetched: Callable[[Any], bool],
) -> GenericLevel:
    """The level of a generic foreign key, up to its grouping by content type."""
    return GenericLevel(
        instances=instances,
        keys=[generic_key(prefetcher, obj) for obj in instances],
        read_key=lambda obj: generic_key(prefetcher, obj),
        aliases=[obj._state.db for obj in instances],
        groups=generic.group_instances(prefetcher, instances),
        field=prefetcher.field,
        mode=instances[0]._state.fetch_mode,
        lookup=lookup,
        level=level,
        is_fetched=is_fetched,
    )


def instance_keys(descriptor: Any, instances: list[Any]) -> tuple[Callable[[Any], Any], list[Any]]:
    """How to read the value an instance's related objects are fetched by (``DEFERRED`` when it is
    deferred, never loading it), and that value of every instance. Read before the level's QuerySet
    is built, whose filter reads the same values: ``assign_level`` compares them again."""
    fields = key_fields(descriptor)

    def read_key(obj: Any) -> Any:
        if deferred_read(fields, obj) is not None:
            return DEFERRED
        return ForeignObject.get_instance_value_for_fields(obj, fields)  # ty: ignore[missing-attribute] - missing from django-types

    return read_key, [read_key(obj) for obj in instances]


def take_lookups(rel_qs: Any) -> list[Any]:
    """The ``prefetch_related`` lookups of the level's QuerySet, which ``prefetch_related_objects`` runs
    with its own; the QuerySet keeps none."""
    # We have to handle the possibility that the QuerySet we just got back contains some
    # prefetch_related lookups. We don't want to trigger the prefetch_related functionality by
    # evaluating the query. Rather, we need to merge in the prefetch_related lookups.
    # Copy the lookups in case it is a Prefetch object which could be reused later (happens in
    # nested prefetch_related).
    additional_lookups = [
        copy.copy(additional_lookup) for additional_lookup in rel_qs._prefetch_related_lookups
    ]
    if additional_lookups:
        # Don't need to clone because the manager should have given us a fresh instance, so we access
        # an internal instead of using public interface for performance reasons.
        rel_qs._prefetch_related_lookups = ()
    return additional_lookups


def prepare_level(
    prepared: Prepared,
    keys: tuple[Callable[[Any], Any], list[Any]],
    instances: list[Any],
    lookup: Any,
    level: int,
    is_fetched: Callable[[Any], bool],
    cached_before: dict[int, frozenset[str]],
) -> Level:
    """``prefetch_one_level`` between ``get_prefetch_querysets`` and ``list(rel_qs)``; ``keys`` and
    ``cached_before`` are the answers of :func:`instance_keys` before the relation is prepared and of
    :func:`cached_names` before the first request of the level."""
    read_key, instance_values = keys
    match_keys = prepared.match_keys
    if match_keys is None:
        match_keys = [prepared.instance_attr(obj) for obj in instances]
    if not prepared.single and not lookup.get_current_to_attr(level)[1]:
        is_fetched = _filled_since(prepared.cache_name, cached_before, is_fetched)
    return Level(
        instances=instances,
        keys=instance_values,
        read_key=read_key,
        prepared=prepared,
        match_keys=match_keys,
        lookup=lookup,
        level=level,
        is_fetched=is_fetched,
    )


def cached_names(instances: Collection[Any], through_attr: str) -> dict[int, frozenset[str]]:
    """The many-valued relations each instance (by ``id``) has cached now; empty when ``through_attr``
    is not one."""
    if not is_many_valued(getattr(type(next(iter(instances))), through_attr, None)):
        return {}
    return {id(obj): frozenset(obj._prefetched_objects_cache) for obj in instances}


def _filled_since(
    cache_name: str, before: dict[int, frozenset[str]], is_fetched: Callable[[Any], bool]
) -> Callable[[Any], bool]:
    """``is_fetched``, true as well for an instance whose ``cache_name`` was filled since ``before``.
    Django's ``is_fetched`` looks for the accessor (``shelf_set``) where a reverse many-to-many without
    a ``related_name`` caches under its query name (``shelf``): alone it never sees that a sibling task
    filled the relation. One filled before is prefetched again, as in Django."""
    return lambda obj: (
        is_fetched(obj)
        or (cache_name in obj._prefetched_objects_cache and cache_name not in before[id(obj)])
    )


# -- get_prefetch_querysets, per relation --------------------------------------------------------


def _forward_prefetch_querysets(self: Any, instances: list[Any], querysets: Any = None) -> Prepared:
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
        KeyIn(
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

    def after_evaluation(rel_objs: list[Any], rel_keys: list[Any]) -> None:
        # Since we're going to assign directly in the cache, we must manage the reverse relation
        # cache manually.
        if not remote_field.multiple:
            for rel_obj, rel_key in zip(rel_objs, rel_keys, strict=True):
                instance = instances_dict[rel_key]
                remote_field.set_cached_value(rel_obj, instance)

    return Prepared(
        queryset,
        rel_obj_attr,
        instance_attr,
        True,
        self.field.cache_name,
        related_fields=tuple(self.field.foreign_related_fields),
        after_evaluation=after_evaluation,
        evaluated_with_lookups=not remote_field.multiple,
    )


def _reverse_prefetch_querysets(self: Any, instances: list[Any], querysets: Any = None) -> Prepared:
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

    def after_evaluation(rel_objs: list[Any], rel_keys: list[Any]) -> None:
        # Since we're going to assign directly in the cache, we must manage the reverse relation
        # cache manually.
        for rel_obj, rel_key in zip(rel_objs, rel_keys, strict=True):
            instance = instances_dict[rel_key]
            self.related.field.set_cached_value(rel_obj, instance)

    return Prepared(
        queryset,
        rel_obj_attr,
        instance_attr,
        True,
        self.related.cache_name,
        related_fields=tuple(self.related.field.local_related_fields),
        after_evaluation=after_evaluation,
        evaluated_with_lookups=True,
    )


def _own_queryset(manager: Any) -> Any:
    """``super().get_queryset()`` of a related manager: its base manager's QuerySet, without the
    relation's filters."""
    return super(type(manager), manager).get_queryset()


def _given_or_own_queryset(manager: Any, instances: list[Any], querysets: Any) -> tuple[Any, bool]:
    """The first lines every many-valued ``get_prefetch_querysets`` shares: the QuerySet to filter,
    and whether its cloning is disabled."""
    _cloning_disabled = False
    if querysets:
        if len(querysets) != 1:
            raise ValueError(
                "querysets argument of get_prefetch_querysets() should have a length of 1."
            )
        queryset = querysets[0]
    else:
        _cloning_disabled = True
        queryset = _own_queryset(manager)._disable_cloning()

    queryset._add_hints(instance=instances[0])
    queryset = queryset.using(queryset._db or manager._db)
    return queryset, _cloning_disabled


def _many_queryset(
    manager: Any, descriptor: Any, instances: list[Any], querysets: Any
) -> ManyPrepared:
    """``RelatedManager`` / ``ManyRelatedManager.get_prefetch_querysets`` up to
    ``_filter_prefetch_queryset``."""
    queryset, cloning_disabled = _given_or_own_queryset(manager, instances, querysets)
    many_to_many = isinstance(descriptor, ManyToManyDescriptor)
    return ManyPrepared(
        descriptor=descriptor,
        manager=manager,
        instances=instances,
        queryset=queryset,
        field_name=manager.query_field_name if many_to_many else manager.field.name,
        cloning_disabled=cloning_disabled,
    )


def filter_many(prepared: ManyPrepared) -> Any:
    """The QuerySet filtered on the instances. A sliced one becomes a filter on a window function
    over its ordering, which is compiled here (the caller opens ``compile_scope`` for it)."""
    return _filter_prefetch_queryset(prepared.queryset, prepared.field_name, prepared.instances)


def finish_reverse_many(many: ManyPrepared, queryset: Any) -> Prepared:
    """``RelatedManager.get_prefetch_querysets`` after its filter."""
    self = many.manager
    rel_obj_attr = self.field.get_local_related_value
    instance_attr = self.field.get_foreign_related_value
    instances_dict = {instance_attr(inst): inst for inst in many.instances}
    # Restore subsequent cloning operations.
    if many.cloning_disabled:
        queryset._enable_cloning()

    def after_evaluation(rel_objs: list[Any], rel_keys: list[Any]) -> None:
        # Since we just bypassed this class' get_queryset(), we must manage the reverse relation
        # manually.
        for rel_obj, rel_key in zip(rel_objs, rel_keys, strict=True):
            if not self.field.is_cached(rel_obj):
                instance = instances_dict[rel_key]
                self.field.set_cached_value(rel_obj, instance)

    return Prepared(
        queryset,
        rel_obj_attr,
        instance_attr,
        False,
        self.field.remote_field.cache_name,
        related_fields=tuple(self.field.local_related_fields),
        after_evaluation=after_evaluation,
        evaluated_with_lookups=True,
    )


def finish_many_to_many(many: ManyPrepared, queryset: Any, alias: str, connection: Any) -> Prepared:
    """``ManyRelatedManager.get_prefetch_querysets`` after its filter. ``connection`` is the wrapper of
    ``alias``, the QuerySet's (Django reads ``connections[queryset.db]``)."""
    self = many.manager
    # M2M: need to annotate the query in order to get the primary model that the secondary model was
    # actually related to. We know that there will already be a join on the join table, so we can just
    # add the select.

    # For non-autocreated 'through' models, can't assume we are dealing with PK values.
    fk = self.through._meta.get_field(self.source_field_name)
    keys = ConnectionKeys(alias, fk)
    join_table = fk.model._meta.db_table
    if AFTER_6_1:
        queryset = queryset.annotate(
            **{
                f"_prefetch_related_val_{f.attname}": Col(join_table, f)
                for f in fk.local_related_fields
            }
        )
    else:
        qn = connection.ops.quote_name
        queryset = queryset.extra(
            select={
                f"_prefetch_related_val_{f.attname}": f"{qn(join_table)}.{qn(f.column)}"
                for f in fk.local_related_fields
            }
        )
    # Restore subsequent cloning operations.
    if many.cloning_disabled:
        queryset._enable_cloning()

    return Prepared(
        queryset,
        _needs_connection,
        _needs_connection,
        False,
        self.prefetch_cache_name,
        match_keys=keys.of_instances(many.instances, connection),
        connection_keys=keys,
    )


def _needs_connection(obj: Any) -> Any:
    raise AssertionError("a many-to-many's match values come from its ConnectionKeys")


def _generic_relation_prefetch_querysets(
    self: Any, instances: list[Any], querysets: Any = None
) -> Prepared:
    """``GenericRelatedObjectManager.get_prefetch_querysets`` (it evaluates nothing). Every
    ContentType it looks up is cached (:func:`relation_types`)."""
    queryset, _cloning_disabled = _given_or_own_queryset(self, instances, querysets)
    # Group instances by content types.
    type_pks = [self.get_content_type(obj).pk for obj in instances]
    content_type_queries = [
        models.Q.create(  # ty: ignore[missing-attribute] - missing from django-types
            [
                (f"{self.content_type_field_name}__pk", content_type_id),
                (f"{self.object_id_field_name}__in", {obj.pk for _type_pk, obj in objs}),
            ]
        )
        for content_type_id, objs in itertools.groupby(
            sorted(zip(type_pks, instances, strict=True), key=lambda pair: pair[0]),
            lambda pair: pair[0],
        )
    ]
    query = models.Q.create(content_type_queries, connector=models.Q.OR)  # ty: ignore[missing-attribute] - missing from django-types
    # We (possibly) need to convert object IDs to the type of the instances' PK in order to match up
    # instances:
    object_id_converter = instances[0]._meta.pk.to_python
    content_type_id_field_name = f"{self.content_type_field_name}_id"
    queryset = queryset.filter(query)
    # Restore subsequent cloning operations.
    if _cloning_disabled:
        queryset._enable_cloning()
    type_pk_of = {id(obj): type_pk for obj, type_pk in zip(instances, type_pks, strict=True)}
    opts = self.model._meta
    return Prepared(
        queryset,
        lambda relobj: (
            object_id_converter(getattr(relobj, self.object_id_field_name)),
            getattr(relobj, content_type_id_field_name),
        ),
        lambda obj: (obj.pk, type_pk_of[id(obj)]),
        False,
        self.prefetch_cache_name,
        related_fields=(
            opts.get_field(self.object_id_field_name),
            opts.get_field(self.content_type_field_name),
        ),
    )


# -- prefetch_one_level, after its evaluation ----------------------------------------------------


def assign_level(level: Level, all_related_objects: list[Any], rel_keys: list[Any]) -> list[Any]:
    """``prefetch_one_level`` after ``list(rel_qs)``: fill each instance's cache (or ``to_attr``)
    from ``all_related_objects``, whose match values are ``rel_keys``.

    An instance whose relation became cached while the evaluation was awaited (a sibling task's
    assignment, a concurrent load) is skipped, never overwritten, and so is one whose key changed
    (a sibling task's ``book.author_id = x``, which caches nothing). The rows were fetched for the
    old keys and the assignment looks each instance up by its key at assignment, as Django's loop
    does, so a new key the batch did not fetch would get ``None`` cached although its related row
    may exist (and a new key a peer had would get that object); a re-keyed instance is left uncached
    in both cases, so a later load fetches its current key (ADR-0010 Decision 8).

    Returns the objects the next level descends to: the loaded ones or, when a sibling task filled
    some of the instances meanwhile, what the instances hold now, so that a deeper lookup reaches the
    objects the caller will see.
    """
    prepared, lookup = level.prepared, level.lookup
    prepared.after_evaluation(all_related_objects, rel_keys)  # the end of `get_prefetch_querysets`
    rel_obj_cache: dict[Any, list[Any]] = {}
    for rel_obj, rel_attr_val in zip(all_related_objects, rel_keys, strict=True):
        rel_obj_cache.setdefault(rel_attr_val, []).append(rel_obj)

    to_attr, as_attr = lookup.get_current_to_attr(level.level)
    # Make sure `to_attr` does not conflict with a field.
    if as_attr and level.instances:
        # We assume that objects retrieved are homogeneous (which is the premise of
        # prefetch_related), so what applies to first object applies to all.
        model = level.instances[0].__class__
        try:
            model._meta.get_field(to_attr)
        except exceptions.FieldDoesNotExist:
            pass
        else:
            msg = "to_attr={} conflicts with a field on the {} model."
            raise ValueError(msg.format(to_attr, model.__name__))

    # Whether or not we're prefetching the last part of the lookup.
    leaf = len(lookup.prefetch_through.split(LOOKUP_SEP)) - 1 == level.level

    # Before the loop: an instance may be listed twice, and is filled when the loop meets it again.
    filled_meanwhile = any(level.is_fetched(obj) for obj in level.instances)
    holders: list[Any] = []  # the instances that hold the relation after the loop
    for obj, key, instance_attr_val in zip(
        level.instances, level.keys, level.match_keys, strict=True
    ):
        # Cached, re-keyed or its key deferred again (`del obj.<attname>`, which Django's getter would
        # load through the instance's mode) during the await: leave it (ADR-0010 Decision 8).
        if level.is_fetched(obj):
            holders.append(obj)
            continue
        if level.read_key(obj) != key:
            continue
        holders.append(obj)
        vals = rel_obj_cache.get(instance_attr_val, [])

        if prepared.single:
            val = vals[0] if vals else None
            if as_attr:
                # A to_attr has been given for the prefetch.
                setattr(obj, to_attr, val)
            else:
                # No to_attr has been given for this prefetch operation. Store the value of the field
                # in the object's field cache (no ported relation returns a descriptor's name).
                obj._state.fields_cache[prepared.cache_name] = val
        elif as_attr:
            setattr(obj, to_attr, vals)
        else:
            manager = getattr(obj, to_attr)
            if leaf and lookup.queryset is not None:
                qs = manager._apply_rel_filters(_unwrap(lookup.queryset)._chain())
            else:
                qs = manager.get_queryset()
            qs._result_cache = vals
            # We don't want the individual qs doing prefetch_related now, since we have merged this
            # into the current work.
            qs._prefetch_done = True
            obj._prefetched_objects_cache[prepared.cache_name] = qs
    if not filled_meanwhile:
        return all_related_objects
    # A many-valued relation is held under its cache name, which may not be its accessor.
    held = to_attr if prepared.single or as_attr else prepared.cache_name
    return related_values(holders, held)

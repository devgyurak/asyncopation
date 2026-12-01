"""The pure halves of Django's deferred-field fetcher for ``afetch()`` (ADR-0010 Decisions 2, 4, 8).

``DeferredAttribute.__get__`` is split at ``instance._state.fetch_mode.fetch(self, instance)``: the
part before it (:func:`field_before_fetch`) answers a loaded field, the MTI parent chain and an
unsaved instance without a query; the part after it (:func:`field_after_fetch`) reads the value the
load wrote. ``fetch_one`` (the ``refresh_from_db(fields=[attname])`` subset) and ``fetch_many`` (the
flat ``values_list().in_bulk()`` branch) are split at their I/O: the QuerySets they evaluate are
built here, the assignments after the evaluation are here, with ADR-0010 Decision 8's re-checks; the
generators that yield the requests live in ``asyncopation.fetch.field``.

No awaits and no I/O. Where ``_check_parent_chain`` would read a deferred link attname, it returns
:class:`~asyncopation._django.fetch.LoadAttname` (Decision 2's nested load). Every value is read
back through the class attribute (``getattr(instance, name)``), so ``FileDescriptor`` and the other
``DeferredAttribute`` subclasses wrap it as attribute access does.
"""

# Ported from django/db/models/query_utils.py::DeferredAttribute.__get__, DeferredAttribute._check_parent_chain, DeferredAttribute.fetch_one, DeferredAttribute.fetch_many @ 6.1.3
# Changes: `__get__` stops where Django calls `fetch_mode.fetch()` (FETCH) and resumes after it
# (`field_after_fetch`); both return `getattr(instance, name)` instead of `data[field_name]` (the
# value through the class attribute, ADR-0010 Decision 2). `_check_parent_chain` returns
# `LoadAttname` instead of reading a deferred link attname. `fetch_one` is the caller's core over the
# `refresh_from_db` subset below; `fetch_many` is split around `in_bulk()`'s evaluation: the pks are
# recorded when the id list is built, and the assignment skips an instance whose attname appeared,
# or whose pk changed, while the query was awaited (Decision 8). A select-for-update base manager and
# one with its own `prefetch_related` lookups are refused before any I/O.
# Ported from django/db/models/base.py::Model.refresh_from_db @ 6.1.3
# Changes: only the `fields=[attname]` call `DeferredAttribute.fetch_one` makes (`using` and
# `from_queryset` None): the `fields is None` branches, `using` and the unused `deferred_fields` are
# left out. Split around `db_instance_qs.get()` (the caller's `get_core`): `refresh_queryset` is the
# part before it (None for the prefetched-objects early return), `write_back` the part after it,
# which writes nothing when the attname appeared or the pk changed during the await (Decision 8),
# and returns a `WriteBack` (the relation fields its loop processed) instead of nothing.
# The write-back's two loops over `related_objects` and `private_fields` clear an entry named like
# the one field loaded, which only a relation can be: kept for structure, untested.
# Ported from django/db/models/query.py::QuerySet.in_bulk @ 6.1.3
# Changes: only `id_list` given, `field_name="pk"` and the `FlatValuesListIterable` branch that
# `DeferredAttribute.fetch_many` reaches (another iterable raises TypeError, as an unported branch);
# the empty-`id_list` early return and the unique-field check are left out (`prepare_many` returns
# None before an empty id list, and `field_name` is always "pk");
# split around the batch size (`BatchSize` request) and the evaluation of each batch (one
# `Evaluate` each): `bulk_query` before, `in_bulk_result` after.

from __future__ import annotations

import operator
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from django.db.models.constants import LOOKUP_SEP
from django.db.models.query import FlatValuesListIterable

from asyncopation._django import query as dq
from asyncopation._django.fetch import FETCH, Fetcher, LoadAttname

__all__ = [
    "Bulk",
    "WriteBack",
    "assign_many",
    "bulk_batches",
    "bulk_query",
    "check_parent_chain",
    "field_after_fetch",
    "field_before_fetch",
    "in_bulk_result",
    "prepare_many",
    "refresh_queryset",
    "skips_write_back",
    "write_back",
]


def check_parent_chain(descriptor: Any, instance: Any) -> Any:
    """Check if the field value can be fetched from a parent field already loaded in the instance.
    This can be done if the to-be fetched field is a primary key field. :class:`LoadAttname` when
    that parent field is deferred."""
    opts = instance._meta
    link_field = opts.get_ancestor_link(descriptor.field.model)
    if descriptor.field.primary_key and descriptor.field != link_field:
        if link_field.attname not in instance.__dict__:
            return LoadAttname(instance, link_field.attname)
        return getattr(instance, link_field.attname)
    return None


def field_before_fetch(fetcher: Fetcher, instance: Any) -> Any:
    """``DeferredAttribute.__get__`` up to ``fetch_mode.fetch()``: the value (read through the class
    attribute), ``AttributeError`` for an unsaved instance, :data:`FETCH` when it must be loaded, or
    :class:`LoadAttname` when the parent chain reads a deferred link attname."""
    descriptor = fetcher.descriptor
    data = instance.__dict__
    field_name = descriptor.field.attname
    if field_name not in data:
        # Let's see if the field is part of the parent chain. If so we might be able to reuse the
        # already loaded value. Refs #18343.
        val = check_parent_chain(descriptor, instance)
        if isinstance(val, LoadAttname):
            return val
        if val is None:
            if not instance._is_pk_set():
                raise AttributeError(
                    f"Cannot retrieve deferred field {field_name!r} from an unsaved model."
                )
            return FETCH
        data[field_name] = val
    return getattr(instance, fetcher.name)


def field_after_fetch(fetcher: Fetcher, instance: Any) -> Any:
    """``DeferredAttribute.__get__`` after ``fetch()``: ``DoesNotExist`` when the load did not
    write the field (its row is gone), else the value through the class attribute."""
    if fetcher.descriptor.field.attname not in instance.__dict__:
        # FETCH_PEERS may not load the field if the instance's row was deleted after the queryset
        # was evaluated.
        msg = f"{instance._meta.object_name} matching query does not exist."
        raise instance._meta.model.DoesNotExist(msg)
    return getattr(instance, fetcher.name)


def _refuse_base_manager(queryset: Any, model: Any, attname: str) -> None:
    """The base manager QuerySets the port cannot evaluate, refused before any I/O."""
    if dq.select_for_update(queryset):
        raise NotImplementedError(
            f"afetch() cannot load {model.__name__}.{attname} through a base manager whose"
            " QuerySet selects for update (select_for_update()): not supported"
        )
    if dq.has_prefetch(queryset):
        raise NotImplementedError(
            f"afetch() cannot load {model.__name__}.{attname} through a base manager whose"
            " QuerySet has its own prefetch_related lookups: not supported"
        )


# -- fetch_one: the refresh_from_db(fields=[attname]) subset ---------------------------------


def refresh_queryset(fetcher: Fetcher, instance: Any) -> Any:
    """``refresh_from_db(fields=[attname])`` up to ``db_instance_qs.get()``: the QuerySet to get, or
    None when the name was in the prefetched-objects cache (deleted there, nothing to query)."""
    fields: Any = [fetcher.descriptor.field.attname]
    prefetched_objects_cache: Any = getattr(instance, "_prefetched_objects_cache", ())
    fields = set(fields)
    for field in fields.copy():
        if field in prefetched_objects_cache:
            del prefetched_objects_cache[field]
            fields.remove(field)
    if not fields:
        return None
    if any(LOOKUP_SEP in f for f in fields):
        raise ValueError(
            f'Found "{LOOKUP_SEP}" in fields argument. Relations and transforms are not allowed in'
            " fields."
        )

    hints = {"instance": instance}
    from_queryset = instance.__class__._base_manager.db_manager(None, hints=hints)

    db_instance_qs = from_queryset.filter(pk=instance.pk)

    # Use provided fields.
    db_instance_qs = db_instance_qs.only(*fields)
    _refuse_base_manager(db_instance_qs, type(instance), fetcher.descriptor.field.attname)
    return db_instance_qs


def skips_write_back(fetcher: Fetcher, instance: Any, key: Any) -> bool:
    """Decision 8's re-check after a load built from the pk ``key``: the attname appeared (another
    task wrote it), or the pk changed, while the query was awaited."""
    return fetcher.descriptor.field.attname in instance.__dict__ or fetcher.key(instance) != key


@dataclass(frozen=True, slots=True)
class WriteBack:
    """What one ``refresh_from_db`` write-back did: the names of the relation fields its loop
    processed (copied or cleared their caches; a field deferred on ``refresh_from_db``'s instance is
    skipped, its cache left as it was)."""

    relations: frozenset[str]

    def covers(self, field: Any) -> bool:
        """Whether the write-back processed ``field``'s relation cache."""
        return field.name in self.relations


def write_back(fetcher: Fetcher, instance: Any, db_instance: Any, key: Any) -> WriteBack | None:
    """``refresh_from_db`` after ``db_instance_qs.get()``: copy the loaded fields and relation
    caches from ``db_instance`` onto ``instance`` and clear the stale ones, as one unit, unless the
    attname appeared or the pk changed during the await (then nothing is written: None). The
    relation fields it processed. As Django's loop, it copies or clears every relation cache it
    processes, also one another task set during the await (ADR-0010 Decision 8's exception for the
    write-back)."""
    if skips_write_back(fetcher, instance, key):
        return None
    relations: set[str] = set()
    fields = {fetcher.descriptor.field.attname}
    non_loaded_fields = db_instance.get_deferred_fields()
    for field in instance._meta.fields:
        if field.attname in non_loaded_fields:
            # This field wasn't refreshed - skip ahead.
            continue
        if field.concrete:
            setattr(instance, field.attname, getattr(db_instance, field.attname))
        # Clear or copy cached foreign keys.
        if field.is_relation:
            relations.add(field.name)
            if field.is_cached(db_instance):
                field.set_cached_value(instance, field.get_cached_value(db_instance))
            elif field.is_cached(instance):
                field.delete_cached_value(instance)

    # Clear cached relations.
    for rel in instance._meta.related_objects:
        if rel.name in fields and rel.is_cached(instance):
            rel.delete_cached_value(instance)

    # Clear cached private relations.
    for field in instance._meta.private_fields:
        if field.name in fields and field.is_relation and field.is_cached(instance):
            field.delete_cached_value(instance)

    instance._state.db = db_instance._state.db
    return WriteBack(frozenset(relations))


# -- fetch_many: values_list(attname, flat=True).in_bulk(pks) ---------------------------------


@dataclass(frozen=True, slots=True)
class Bulk:
    """One prepared ``fetch_many``: the instances to fill with the pk each had when the id list was
    built, and ``in_bulk``'s query before its evaluation."""

    attname: str
    to_fetch: list[Any]
    pks: list[Any]
    queryset: Any  # the QuerySet each batch filters (`values_list("pk", attname)`)
    alias: str  # `self.db` of the values_list QuerySet: the batch size's and the evaluation's
    batch_fields: tuple[Any, ...]  # `[opts.pk]`, as `in_bulk` passes it to `bulk_batch_size`
    id_list: tuple[Any, ...]
    filter_key: str
    get_key: Callable[[Any], Any]
    get_obj: Callable[[Any], Any]


def prepare_many(fetcher: Fetcher, instances: Sequence[Any]) -> Bulk | None:
    """``fetch_many`` up to ``in_bulk``'s batch size: None when no instance needs the field."""
    attname = fetcher.descriptor.field.attname
    db = instances[0]._state.db
    to_fetch = [i for i in instances if attname not in i.__dict__ and i._is_pk_set()]
    if not to_fetch:
        return None
    model = fetcher.descriptor.field.model
    queryset = model._base_manager.using(db).values_list(attname, flat=True)
    _refuse_base_manager(queryset, model, attname)
    pks = [i.pk for i in to_fetch]
    return bulk_query(queryset, attname, to_fetch, pks)


def bulk_query(
    self: Any, attname: str, to_fetch: list[Any], id_list: Any, *, field_name: str = "pk"
) -> Bulk:
    """``self.in_bulk(id_list)`` up to ``bulk_batch_size`` (``self`` a flat ``values_list()``)."""
    if self.query.is_sliced:
        raise TypeError("Cannot use 'limit' or 'offset' with in_bulk().")
    opts = self.model._meta

    qs = self

    get_obj: Callable[[Any], Any] = _same
    get_key: Callable[[Any], Any]

    selected_fields = tuple(
        self.query.selected
        or (
            *self.query.extra_select,
            *self.query.values_select,
            *self.query.annotation_select,
        )
    )

    if issubclass(self._iterable_class, FlatValuesListIterable):
        if self.query.values_select == (field_name,):
            # Mapping field_name to itself.
            get_key = get_obj
        else:
            # Transform it back into a non-flat values_list().
            qs = qs.values_list(field_name, *selected_fields)
            get_key = operator.itemgetter(0)
            get_obj = operator.itemgetter(1)

    else:
        raise TypeError(f"in_bulk() cannot be used with {self._iterable_class.__name__} here.")

    filter_key = f"{field_name}__in"
    id_list = tuple(id_list)
    return Bulk(
        attname=attname,
        to_fetch=to_fetch,
        pks=list(id_list),
        queryset=qs,
        alias=self.db,
        batch_fields=(opts.pk,),
        id_list=id_list,
        filter_key=filter_key,
        get_key=get_key,
        get_obj=get_obj,
    )


def _same(obj: Any) -> Any:
    return obj


def bulk_batches(bulk: Bulk, batch_size: int) -> list[Any]:
    """The QuerySets ``in_bulk`` evaluates, in order: one per batch when the batch size is smaller
    than the id list, else one."""
    # If the database has a limit on the number of query parameters (e.g. SQLite), retrieve objects
    # in batches if necessary.
    id_list = bulk.id_list
    if batch_size and batch_size < len(id_list):
        return [
            bulk.queryset.filter(**{bulk.filter_key: id_list[offset : offset + batch_size]})
            for offset in range(0, len(id_list), batch_size)
        ]
    return [bulk.queryset.filter(**{bulk.filter_key: id_list})]


def in_bulk_result(bulk: Bulk, rows: Sequence[Any]) -> dict[Any, Any]:
    """``in_bulk``'s dictionary from the rows of every batch, in order."""
    return {bulk.get_key(obj): bulk.get_obj(obj) for obj in rows}


def assign_many(fetcher: Fetcher, bulk: Bulk, value_by_pk: dict[Any, Any]) -> None:
    """The end of ``fetch_many``: write each value through ``setattr``, except on an instance whose
    attname appeared, or whose pk changed, while the query was awaited (Decision 8: kept as it is,
    or left deferred). A row that is gone leaves the instance deferred, as in Django."""
    for instance, pk in zip(bulk.to_fetch, bulk.pks, strict=True):
        if skips_write_back(fetcher, instance, pk):
            continue
        if pk in value_by_pk:
            setattr(instance, bulk.attname, value_by_pk[pk])

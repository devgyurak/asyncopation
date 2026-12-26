"""``QuerySet.in_bulk`` split at its I/O, for ``ain_bulk()`` and for the ``fetch_many`` of a deferred
field (ADR-0010 Decision 4).

:func:`prepare` is everything before the batch size, :func:`batches` the QuerySets to evaluate once it
is known, :func:`result` the dictionary built from their rows. The generator that yields the
requests is ``asyncopation.engine.cores.in_bulk_core``. No awaits and no I/O.
"""

# Ported from django/db/models/query.py::QuerySet.in_bulk @ 6.1.3
# Changes: split around `connections[self.db].ops.bulk_batch_size()` and the evaluation; the
# QuerySets evaluated are engine-owned clones in the raising fetch mode; a `field_name` the QuerySet
# defers is selected (`_with_the_key`), where Django loads it with one query per instance.

from __future__ import annotations

import operator
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from django.db.models.query import (
    FlatValuesListIterable,
    ModelIterable,
    NamedValuesListIterable,
    ValuesIterable,
    ValuesListIterable,
)

from asyncopation._django.query import own_clone, raise_on_fetch, selected_names

__all__ = ["InBulk", "batches", "prepare", "result", "whole"]


@dataclass(frozen=True, slots=True)
class InBulk:
    """One ``in_bulk`` call before its evaluation."""

    queryset: Any  # the QuerySet each batch filters
    # `self.db` when there is an `id_list`, for the batch size; each batch resolves its own, as in Django
    alias: str | None
    batch_fields: tuple[Any, ...]  # `[opts.pk]`, as `in_bulk` passes it to `bulk_batch_size`
    id_list: tuple[Any, ...] | None  # None: the whole QuerySet
    filter_key: str
    get_key: Callable[[Any], Any]
    get_obj: Callable[[Any], Any]


def _same(obj: Any) -> Any:
    return obj


def prepare(self: Any, id_list: Any = None, *, field_name: str = "pk") -> InBulk | None:
    """``self.in_bulk(id_list, field_name=field_name)`` up to ``bulk_batch_size``; None for an empty
    ``id_list`` (the result is ``{}``)."""
    if self.query.is_sliced:
        raise TypeError("Cannot use 'limit' or 'offset' with in_bulk().")
    if id_list is not None and not id_list:
        return None
    opts = self.model._meta
    unique_fields = [
        constraint.fields[0]
        for constraint in opts.total_unique_constraints
        if len(constraint.fields) == 1
    ]
    if (
        field_name != "pk"
        and not opts.get_field(field_name).unique
        and field_name not in unique_fields
        and self.query.distinct_fields != (field_name,)
    ):
        raise ValueError(f"in_bulk()'s field_name must be a unique field but {field_name!r} isn't.")

    qs = self
    get_obj: Callable[[Any], Any] = _same
    get_key: Callable[[Any], Any]

    extra_select, annotation_select = selected_names(self.query)
    selected_fields = tuple(
        self.query.selected
        or (
            *extra_select,
            *self.query.values_select,
            *annotation_select,
        )
    )

    if issubclass(self._iterable_class, ModelIterable):
        if field_name != "pk":
            qs = _with_the_key(qs, opts.get_field(field_name))
        get_key = operator.attrgetter(field_name)

    elif issubclass(self._iterable_class, ValuesIterable):
        if field_name not in self.query.values_select:
            qs = qs.values(field_name, *selected_fields)

            def get_obj(obj: Any) -> Any:
                # We can safely mutate the dictionaries returned by ValuesIterable here, since they
                # are limited to the scope of this function, and get_key runs before get_obj.
                del obj[field_name]
                return obj

        get_key = operator.itemgetter(field_name)

    elif issubclass(self._iterable_class, ValuesListIterable):
        try:
            field_index = selected_fields.index(field_name)
        except ValueError:
            # field_name isn't selected, so add it.
            field_index = 0
            if issubclass(self._iterable_class, NamedValuesListIterable):
                kwargs = {"named": True}
            else:
                kwargs = {}
                get_obj = operator.itemgetter(slice(1, None))
            qs = qs.values_list(field_name, *selected_fields, **kwargs)

        get_key = operator.itemgetter(field_index)

    elif issubclass(self._iterable_class, FlatValuesListIterable):
        if self.query.values_select == (field_name,):
            # Mapping field_name to itself.
            get_key = get_obj
        else:
            # Transform it back into a non-flat values_list().
            qs = qs.values_list(field_name, *selected_fields)
            get_key = operator.itemgetter(0)
            get_obj = operator.itemgetter(1)

    else:
        raise TypeError(f"in_bulk() cannot be used with {self._iterable_class.__name__}.")

    return InBulk(
        queryset=qs,
        alias=None if id_list is None else self.db,
        batch_fields=(opts.pk,),
        id_list=None if id_list is None else tuple(id_list),
        filter_key=f"{field_name}__in",
        get_key=get_key,
        get_obj=get_obj,
    )


def _with_the_key(queryset: Any, field: Any) -> Any:
    """``queryset`` with ``field`` loaded although ``defer()`` / ``only()`` left it out: ``result``
    reads it on every instance, which would load it lazily."""
    names, defer = queryset.query.deferred_loading
    names = set(names)
    key = {field.name, field.attname}
    loaded = names - key if defer else names | {field.name}
    if not names or loaded == names or (not defer and key & names):
        return queryset
    queryset = queryset._chain()
    queryset.query.deferred_loading = frozenset(loaded), defer
    return queryset


def batches(bulk: InBulk, batch_size: int) -> list[Any]:
    """The QuerySets ``in_bulk`` evaluates for its ``id_list``, in order: one per batch when the batch
    size is smaller than the list, else one."""
    # If the database has a limit on the number of query parameters (e.g. SQLite), retrieve objects
    # in batches if necessary.
    id_list = bulk.id_list or ()
    if batch_size and batch_size < len(id_list):
        parts = [
            id_list[offset : offset + batch_size] for offset in range(0, len(id_list), batch_size)
        ]
    else:
        parts = [id_list]
    return [
        raise_on_fetch(own_clone(bulk.queryset.filter(**{bulk.filter_key: part}), bulk.queryset))
        for part in parts
    ]


def whole(bulk: InBulk) -> Any:
    """The QuerySet ``in_bulk()`` without an ``id_list`` evaluates."""
    return raise_on_fetch(bulk.queryset._chain())


def result(bulk: InBulk, rows: Sequence[Any]) -> dict[Any, Any]:
    """``in_bulk``'s dictionary from the rows of every batch, in order."""
    return {bulk.get_key(obj): bulk.get_obj(obj) for obj in rows}

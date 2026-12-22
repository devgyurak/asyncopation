"""``QuerySet.create`` / ``bulk_create`` / ``get_or_create`` / ``update_or_create`` and the related
managers' versions around their I/O (ADR-0014 Decisions 2, 3, 7 and 12).

What a manager or a QuerySet class may not override, what a related manager adds to the arguments, and
the synchronous stretches of ``bulk_create`` that the cores in ``asyncopation.writes.bulk`` call. No
awaits and no I/O.
"""

# Ported from django/db/models/query.py::QuerySet.create, QuerySet.bulk_create, QuerySet._handle_order_with_respect_to, QuerySet._batched_insert, QuerySet._insert, QuerySet.update_or_create @ 6.1.3
# Ported from django/db/models/fields/related_descriptors.py::create_reverse_many_to_one_manager.RelatedManager.create, create_reverse_many_to_one_manager.RelatedManager.get_or_create, create_reverse_many_to_one_manager.RelatedManager.update_or_create @ 6.1.3
# Ported from django/contrib/contenttypes/fields.py::create_generic_related_manager.GenericRelatedObjectManager.create, create_generic_related_manager.GenericRelatedObjectManager.get_or_create, create_generic_related_manager.GenericRelatedObjectManager.update_or_create @ 6.1.3
# Changes: `create` stops before `obj.save()`; the related managers' methods stop before `super()`'s and
# answer the model or QuerySet and the alias; of `update_or_create` only the choice of `update_fields` is
# here (the rest is in `asyncopation.writes.api`); `bulk_create` is cut at the `_order` query and at each INSERT,
# its `connections[self.db]` is the compile-only wrapper, and its options are checked against the write
# alias (Django reads the features before it sets `_for_write`); `_insert` returns the query.

from __future__ import annotations

import operator
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import reduce
from types import FunctionType
from typing import Any

from django.db.models import AutoField, Field, Max, Q, QuerySet
from django.db.models.constants import OnConflict
from django.db.models.sql.subqueries import InsertQuery
from django.db.models.utils import resolve_callables  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation._django.managers import MANAGER_METHOD_CODE

__all__ = [
    "BulkCreate",
    "Orders",
    "assign_orders",
    "assign_returned",
    "batches",
    "bulk_create_options",
    "bulk_insert_query",
    "check_bulk_create",
    "create_target",
    "new_instance",
    "next_orders",
    "prepare_bulk_create",
    "refuse_overrides",
    "resolve_callables",
    "update_or_create_fields",
    "write_alias",
]


# -- what may not be created this way (ADR-0014 Decision 2) ---------------------------------------------
# Per name: its two methods and the QuerySet methods Django's version runs on ``self``.
_DJANGO_RUNS = {
    name: {method: vars(QuerySet)[method] for method in (name, f"a{name}", *runs)}
    for name, runs in {
        "create": (),
        "bulk_create": ("_insert", "_batched_insert"),
        "update": (),
        "bulk_update": ("update",),
        "get_or_create": ("get", "create"),
        "update_or_create": ("get_or_create", "get", "create"),
    }.items()
}
# What a related manager defines itself: it adds its relation to the arguments.
_RELATED = frozenset({"create", "get_or_create", "update_or_create"})
# The classes Django generates for a related manager, as (module, qualified name).
_REVERSE = (
    "django.db.models.fields.related_descriptors",
    "create_reverse_many_to_one_manager.<locals>.RelatedManager",
)
_MANY = (
    "django.db.models.fields.related_descriptors",
    "create_forward_many_to_many_manager.<locals>.ManyRelatedManager",
)
_GENERIC = (
    "django.contrib.contenttypes.fields",
    "create_generic_related_manager.<locals>.GenericRelatedObjectManager",
)


def _definitions(manager: Any, name: str) -> list[Any]:
    """What the classes of ``manager``'s MRO define as ``name``, nearest first."""
    return [vars(klass)[name] for klass in type(manager).__mro__ if name in vars(klass)]


def _is_django_copy(value: Any, name: str) -> bool:
    """Whether ``value`` is the QuerySet method ``name`` as Django copies it onto a manager class."""
    return (
        isinstance(value, FunctionType)
        and value.__code__ is MANAGER_METHOD_CODE
        and value.__name__ == name
    )


def _kind(manager: Any) -> tuple[str, str]:
    return type(manager).__module__, type(manager).__qualname__


def refuse_overrides(manager: Any, queryset: Any, name: str) -> None:
    """``NotImplementedError`` for ``a<name>()`` when the QuerySet class, or the class of the
    ``manager`` that ``aq()`` wrapped (None: a QuerySet), overrides what Django runs for ``name``, and
    for the names a many-to-many manager extends with a row of its through table."""
    queryset_class = type(queryset)
    for method, django_s in _DJANGO_RUNS[name].items():
        if getattr(queryset_class, method) is not django_s:
            raise _override_error(queryset_class, method, name)
    if manager is None:
        return
    kind = _kind(manager)
    if name in _RELATED and kind == _MANY:
        raise NotImplementedError(
            f"a{name}() of a many-to-many manager is not supported: it also adds the row of the through"
            " table; create the object, then the row of the relation's through model"
        )
    for method in (name, f"a{name}"):
        definitions = _definitions(manager, method)
        if name in _RELATED and kind in (_REVERSE, _GENERIC):
            definitions = definitions[1:]  # the related manager's own, which `create_target` ports
        if definitions and not _is_django_copy(definitions[0], method):
            raise _override_error(type(manager), method, name)


def _override_error(owner: type, method: str, name: str) -> NotImplementedError:
    return NotImplementedError(
        f"a{name}() of a {owner.__qualname__}: the class overrides {method}(), which asyncopation's port"
        f" of Django's {name}() would bypass"
    )


# -- QuerySet.create and the related managers' -----------------------------------------------------------
def write_alias(queryset: Any) -> str:
    """``self._for_write = True`` and ``self.db`` (it asks the router: outside any scope)."""
    queryset._for_write = True
    return queryset.db


def create_target(
    manager: Any, queryset: Any, kwargs: dict[str, Any], *, drop_prefetched: bool
) -> tuple[Any, str]:
    """The model and the alias of ``create(**kwargs)``, ``get_or_create`` or ``update_or_create``; the
    relation a related ``manager`` stands for is added to ``kwargs``. Only ``create`` drops the relation's
    prefetched cache (``drop_prefetched``)."""
    kind = None if manager is None else _kind(manager)
    if kind == _REVERSE:
        manager._check_fk_val()
        if drop_prefetched:
            manager._remove_prefetched_objects()
        kwargs[manager.field.name] = manager.instance
    elif kind == _GENERIC:
        if drop_prefetched:
            manager._remove_prefetched_objects()
        kwargs[manager.content_type_field_name] = manager.content_type
        kwargs[manager.object_id_field_name] = manager.pk_val
    else:
        return queryset.model, write_alias(queryset)
    # `router.db_for_write(self.model, instance=self.instance)`
    routed: Any = QuerySet(model=manager.model, hints={"instance": manager.instance})
    return queryset.model, write_alias(routed)


def new_instance(model: Any, kwargs: dict[str, Any]) -> Any:
    """``model(**kwargs)`` as ``QuerySet.create`` builds it."""
    reverse_one_to_one_fields = frozenset(kwargs).intersection(
        model._meta._reverse_one_to_one_field_names
    )
    if reverse_one_to_one_fields:
        raise ValueError(
            "The following fields do not exist in this model: {}".format(
                ", ".join(reverse_one_to_one_fields)
            )
        )
    return model(**kwargs)


# -- QuerySet.update_or_create ------------------------------------------------------------------------------
def update_or_create_fields(model: Any, update_defaults: dict[str, Any]) -> set[str] | None:
    """The ``update_fields`` of the save of a found object; None: every field is saved."""
    update_fields = set(update_defaults)
    concrete_field_names = model._meta._non_pk_concrete_field_names
    # update_fields does not support non-concrete fields.
    if not concrete_field_names.issuperset(update_fields):
        return None
    # Add fields which are set on pre_save(), e.g. auto_now fields. This is to maintain backward
    # compatibility as these fields are not updated unless explicitly specified in the update_fields list.
    pk_fields = model._meta.pk_fields
    for local_field in model._meta.local_concrete_fields:
        if not (local_field in pk_fields or local_field.__class__.pre_save is Field.pre_save):
            update_fields.add(local_field.name)
            if local_field.name != local_field.attname:
                update_fields.add(local_field.attname)
    return update_fields


# -- QuerySet.bulk_create ---------------------------------------------------------------------------------
@dataclass(slots=True)
class BulkCreate:
    """One ``bulk_create`` call: its arguments, then what it inserts."""

    queryset: Any  # on the write alias
    using: str
    batch_size: int | None
    update_fields: Any
    unique_fields: Any
    on_conflict: Any = None
    objs_with_pk: list[Any] = field(default_factory=list)
    objs_without_pk: list[Any] = field(default_factory=list)


def check_bulk_create(model: Any, batch_size: int | None) -> None:
    """The checks ``bulk_create`` makes before it looks at the objects."""
    if batch_size is not None and batch_size <= 0:
        raise ValueError("Batch size must be a positive integer.")
    # Check that the parents share the same concrete model with the our model to detect the
    # inheritance pattern ConcreteGrandParent -> MultiTableParent -> ProxyChild. Simply checking
    # model._meta.proxy would not identify that case as involving multiple tables.
    for parent in model._meta.all_parents:
        if parent._meta.concrete_model is not model._meta.concrete_model:
            raise ValueError("Can't bulk create a multi-table inherited model")


def prepare_bulk_create(
    queryset: Any, batch_size: int | None, update_fields: Any, unique_fields: Any
) -> BulkCreate:
    """The fields of the options by name, and the write alias."""
    opts = queryset.model._meta
    if unique_fields:
        # Primary key is allowed in unique_fields.
        unique_fields = [
            opts.get_field(opts.pk.name if name == "pk" else name) for name in unique_fields
        ]
    if update_fields:
        update_fields = [opts.get_field(name) for name in update_fields]
    using = write_alias(queryset)
    return BulkCreate(queryset.using(using), using, batch_size, update_fields, unique_fields)


def bulk_create_options(bulk: BulkCreate, ignore_conflicts: bool, update_conflicts: bool) -> Any:
    """``_check_bulk_create_options``: the ``OnConflict``. Runs inside ``compile_scope`` of the alias."""
    return bulk.queryset._check_bulk_create_options(
        ignore_conflicts, update_conflicts, bulk.update_fields, bulk.unique_fields
    )


@dataclass(frozen=True, slots=True)
class Orders:
    """The ``_order`` query of new objects of an ``order_with_respect_to`` model."""

    queryset: Any
    groups: list[tuple[Any, tuple[Any, ...]]]


def next_orders(bulk: BulkCreate, objs: list[Any]) -> Orders | None:
    """The first half of ``_handle_order_with_respect_to``."""
    model = bulk.queryset.model
    order_wrt = model._meta.order_with_respect_to
    if not (objs and order_wrt):
        return None
    get_filter_kwargs_for_object = order_wrt.get_filter_kwargs_for_object
    attnames = list(get_filter_kwargs_for_object(objs[0]))
    groups = [(obj, tuple(get_filter_kwargs_for_object(obj).values())) for obj in objs]
    group_keys = {group_key for _, group_key in groups}
    filters = [
        Q.create(list(zip(attnames, group_key, strict=False)))  # ty: ignore[missing-attribute] - missing from django-types
        for group_key in group_keys
    ]
    queryset = (
        model._base_manager.using(bulk.using)
        .filter(reduce(operator.or_, filters))
        .values_list(*attnames)
        .annotate(_order__max=Max("_order") + 1)
    )
    return Orders(queryset, groups)


def assign_orders(orders: Orders, rows: Sequence[Any]) -> None:
    """The second half of ``_handle_order_with_respect_to``."""
    # Create mapping of group values to max order.
    group_next_orders = dict.fromkeys((group_key for _, group_key in orders.groups), 0)
    group_next_orders.update((tuple(group_key), next_order) for *group_key, next_order in rows)
    # Assign _order values to new objects.
    for obj, group_key in orders.groups:
        if getattr(obj, "_order", None) is None:
            obj._order = group_next_orders[group_key]
            group_next_orders[group_key] += 1


def _insert_fields(model: Any, *, with_pk: bool) -> list[Any]:
    fields = [f for f in model._meta.concrete_fields if not f.generated]
    return fields if with_pk else [f for f in fields if not isinstance(f, AutoField)]


def batches(bulk: BulkCreate, objs: list[Any], *, with_pk: bool) -> tuple[list[list[Any]], Any]:
    """The batches of ``_batched_insert`` and its returning fields. Runs inside ``compile_scope`` of the
    alias."""
    model = bulk.queryset.model
    connection = InsertQuery(model).get_compiler(bulk.using).connection
    fields = _insert_fields(model, with_pk=with_pk)
    max_batch_size = max(connection.ops.bulk_batch_size(fields, objs), 1)
    batch_size = min(bulk.batch_size, max_batch_size) if bulk.batch_size else max_batch_size
    returning_fields = (
        tuple(model._meta.db_returning_fields)
        if connection.features.can_return_rows_from_bulk_insert
        and (bulk.on_conflict is None or bulk.on_conflict == OnConflict.UPDATE)
        else ()
    )
    return [objs[i : i + batch_size] for i in range(0, len(objs), batch_size)], returning_fields


def bulk_insert_query(bulk: BulkCreate, batch: list[Any], *, with_pk: bool) -> Any:
    """The ``InsertQuery`` of one batch."""
    model = bulk.queryset.model
    query = InsertQuery(
        model,
        on_conflict=bulk.on_conflict,
        update_fields=bulk.update_fields,
        unique_fields=bulk.unique_fields,
    )
    query.insert_values(_insert_fields(model, with_pk=with_pk), batch, raw=False)
    return query


def assign_returned(
    bulk: BulkCreate, objs: list[Any], returned: list[Any], *, with_pk: bool, returning: bool
) -> None:
    """Set the returned columns and ``_state`` on the inserted objects. Without a pk only an object whose
    row came back is known to be saved."""
    fields = bulk.queryset.model._meta.db_returning_fields
    if not with_pk and returning and bulk.on_conflict is None:
        assert len(returned) == len(objs)
    for obj, results in zip(objs, returned, strict=False):
        for result, returned_field in zip(results, fields, strict=False):
            setattr(obj, returned_field.attname, result)
    for obj in objs if with_pk else objs[: len(returned)]:
        obj._state.adding = False
        obj._state.db = bulk.using

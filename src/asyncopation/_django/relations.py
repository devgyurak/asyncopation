"""``add`` / ``remove`` / ``clear`` / ``set`` of Django's related managers around their I/O (ADR-0021).

Three managers have them: the many-to-many one, that of a reverse foreign key and that of a generic
relation. Each function here is a synchronous stretch between two statements of theirs: what is checked and
assigned, and the QuerySet the next statement is made of. No awaits and no I/O. ``manager`` is always the
related manager Django made; the parts of it that do no I/O are called as they are.
"""

# Ported from django/db/models/fields/related_descriptors.py::create_reverse_many_to_one_manager.RelatedManager.add, create_reverse_many_to_one_manager.RelatedManager.remove, create_reverse_many_to_one_manager.RelatedManager.clear, create_reverse_many_to_one_manager.RelatedManager._clear, create_reverse_many_to_one_manager.RelatedManager.set @ 6.1.3
# Ported from django/db/models/fields/related_descriptors.py::create_forward_many_to_many_manager.ManyRelatedManager._add_items, create_forward_many_to_many_manager.ManyRelatedManager._get_missing_target_ids, create_forward_many_to_many_manager.ManyRelatedManager._remove_items, create_forward_many_to_many_manager.ManyRelatedManager._clear_base, create_forward_many_to_many_manager.ManyRelatedManager.set_base @ 6.1.3
# Ported from django/contrib/contenttypes/fields.py::create_generic_related_manager.GenericRelatedObjectManager.add, create_generic_related_manager.GenericRelatedObjectManager.remove, create_generic_related_manager.GenericRelatedObjectManager.set @ 6.1.3
# Changes: each method is cut at its statements, its transaction and its signals, which are in
# `asyncopation.relations`; the alias is `relation_alias()`; a key the method reads that is deferred is
# loaded by the caller first (`deferred_key`), one query for all objects instead of one per object.

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from django.db.models import QuerySet, signals

from asyncopation._django.create import GENERIC, MANY, REVERSE, manager_kind, write_alias
from asyncopation._django.fetch import deferred_read

__all__ = [
    "GENERIC",
    "MANY",
    "REVERSE",
    "add_plan",
    "assign_none",
    "assign_owner",
    "check_owner",
    "clearing",
    "current_objects",
    "current_target_ids",
    "deferred_key",
    "forget_prefetched",
    "has_receivers",
    "m2m_changed",
    "manager_kind",
    "missing_ids",
    "none_values",
    "owner_values",
    "related_among",
    "relation_alias",
    "removed_ids",
    "removing",
    "rows_of",
    "split_objects",
    "split_targets",
    "taken_ids",
    "target_ids",
    "through_queryset",
    "through_rows",
]

m2m_changed = signals.m2m_changed


# -- every manager -----------------------------------------------------------------------------------------
def relation_alias(manager: Any) -> str:
    """``router.db_for_write(<the model whose rows change>, instance=self.instance)``."""
    model = manager.through if manager_kind(manager) == MANY else manager.model
    routed: Any = QuerySet(model=model, hints={"instance": manager.instance})
    return write_alias(routed)


def forget_prefetched(manager: Any) -> None:
    manager._remove_prefetched_objects()


def deferred_key(manager: Any, obj: Any) -> str | None:
    """The next deferred field the method would read of ``obj`` to know its key, or None."""
    if not isinstance(obj, manager.model):
        return None
    kind = manager_kind(manager)
    if kind == MANY:
        return deferred_read(manager.target_field.foreign_related_fields, obj)
    if kind == REVERSE:
        return deferred_read(manager.field.local_related_fields, obj)
    return None  # the pk is never deferred


# -- the reverse foreign key and the generic relation ----------------------------------------------------------
def check_owner(manager: Any) -> None:
    """The reverse foreign key's check that the instance has the value its rows refer to."""
    if manager_kind(manager) == REVERSE:
        manager._check_fk_val()


def _wrong_model(manager: Any, obj: Any) -> TypeError:
    return TypeError(f"'{manager.model._meta.object_name}' instance expected, got {obj!r}")


def owner_values(manager: Any) -> dict[str, Any]:
    """The fields of a related object that refer to the instance, with their values."""
    if manager_kind(manager) == REVERSE:
        return {manager.field.name: manager.instance}
    return {
        manager.content_type_field_name: manager.content_type,
        manager.object_id_field_name: manager.pk_val,
    }


def none_values(manager: Any) -> dict[str, Any]:
    return {manager.field.name: None}


def assign_none(manager: Any, obj: Any) -> None:
    setattr(obj, manager.field.name, None)


def assign_owner(manager: Any, obj: Any) -> None:
    """``check_and_update_obj``."""
    if not isinstance(obj, manager.model):
        raise _wrong_model(manager, obj)
    for name, value in owner_values(manager).items():
        setattr(obj, name, value)


def has_method(manager: Any, name: str) -> bool:
    """Whether Django gives a related ``manager`` its ``name`` (``add`` or ``aadd``): a foreign key that is not
    nullable has no ``remove()`` and ``clear()``, and one that the manager shows is of the project's class."""
    always = name.removeprefix("a") not in ("remove", "clear") or name in ("add", "aadd")
    return always or manager_kind(manager) != REVERSE or manager.field.null


def base_queryset(manager: Any) -> Any:
    """``self.model._base_manager.all()``: the class that ``add(bulk=True)`` updates with."""
    return manager.model._base_manager.all()


def rows_of(manager: Any, objs: Iterable[Any], using: str) -> Any:
    """The rows of ``add(*objs, bulk=True)``: the objects are checked and assigned as Django does it."""

    def check_saved(obj: Any) -> None:
        if obj._state.adding or obj._state.db != using:
            raise ValueError(
                f"{obj!r} instance isn't saved. Use bulk=False or save the object first."
            )

    # The two managers check an object in a different order.
    steps = [lambda obj: assign_owner(manager, obj), check_saved]
    if manager_kind(manager) == GENERIC:
        steps.reverse()
    pks = []
    for obj in objs:
        for step in steps:
            step(obj)
        pks.append(obj.pk)
    return manager.model._base_manager.using(using).filter(pk__in=pks)


def related_among(manager: Any, objs: Sequence[Any]) -> Any:
    """The rows of ``remove(*objs)``: those of ``objs``, which must belong to the instance."""
    if manager_kind(manager) == GENERIC:
        return manager.filter(pk__in=[obj.pk for obj in objs])
    val = manager.field.get_foreign_related_value(manager.instance)
    old_ids = set()
    for obj in objs:
        if not isinstance(obj, manager.model):
            raise _wrong_model(manager, obj)
        # Is obj actually part of this descriptor set?
        if manager.field.get_local_related_value(obj) != val:
            raise manager.field.remote_field.model.DoesNotExist(
                f"{obj!r} is not related to {manager.instance!r}."
            )
        old_ids.add(obj.pk)
    return manager.filter(pk__in=old_ids)


def current_objects(manager: Any, using: str) -> Any:
    """The QuerySet of the objects ``set()`` compares with."""
    return manager.using(using).all()


def split_objects(old: Iterable[Any], objs: Iterable[Any]) -> tuple[list[Any], list[Any]]:
    """The objects ``set()`` removes and those it adds."""
    old_objs = set(old)
    new_objs = []
    for obj in objs:
        if obj in old_objs:
            old_objs.remove(obj)
        else:
            new_objs.append(obj)
    return list(old_objs), new_objs


# -- the many-to-many manager ------------------------------------------------------------------------------
def through_queryset(manager: Any, using: str | None = None) -> Any:
    """``self.through._default_manager.using(db)``."""
    return manager.through._default_manager.using(using)


def has_receivers(manager: Any) -> bool:
    return m2m_changed.has_listeners(manager.through)


def target_ids(manager: Any, target_field_name: str, objs: Sequence[Any]) -> set[Any]:
    """The keys of ``objs`` (it asks the router whether the relation is allowed: outside any scope)."""
    return manager._get_target_ids(target_field_name, objs)


def add_plan(manager: Any, using: str, source_field_name: str) -> tuple[bool, bool, bool]:
    """Whether conflicts can be ignored, signals must be sent, and both allow the INSERT at once. Runs
    inside ``compile_scope`` of ``using``."""
    return manager._get_add_plan(using, source_field_name)


def taken_ids(
    manager: Any, source_field_name: str, target_field_name: str, using: str, ids: set[Any]
) -> Any:
    """The QuerySet of those of ``ids`` that are assigned already."""
    return (
        through_queryset(manager, using)
        .values_list(target_field_name, flat=True)
        .filter(
            **{source_field_name: manager.related_val[0], f"{target_field_name}__in": ids},
        )
    )


def missing_ids(ids: set[Any], taken: Iterable[Any]) -> set[Any]:
    return ids.difference(taken)


def through_rows(
    manager: Any,
    source_field_name: str,
    target_field_name: str,
    ids: Iterable[Any],
    defaults: dict[str, Any],
) -> list[Any]:
    """The new rows of the through table. The fast path of Django gives them no ``defaults``: its through
    table has no other fields."""
    return [
        manager.through(
            **defaults,
            **{
                f"{source_field_name}_id": manager.related_val[0],
                f"{target_field_name}_id": target_id,
            },
        )
        for target_id in ids
    ]


def default_queryset(manager: Any) -> Any:
    """``super().get_queryset()``: every object of the model, by its own manager; no prefetched result."""
    return super(type(manager), manager).get_queryset()


def removed_ids(manager: Any, objs: Iterable[Any]) -> set[Any]:
    """What ``remove(*objs)`` tells the receivers it removes: the keys, and a value as it was given."""
    return {
        manager.target_field.get_foreign_related_value(obj)[0]
        if isinstance(obj, manager.model)
        else obj
        for obj in objs
    }


def removing(manager: Any, old_ids: set[Any], using: str) -> Any:
    """The rows of the through table that ``remove()`` deletes."""
    target_model_qs = default_queryset(manager)
    if target_model_qs._has_filters():
        name = manager.target_field.target_field.attname
        old_vals = target_model_qs.using(using).filter(**{f"{name}__in": old_ids})
    else:
        old_vals = old_ids
    return through_queryset(manager, using).filter(manager._build_remove_filters(old_vals))


def clearing(manager: Any, using: str) -> Any:
    """The rows of the through table that ``clear()`` deletes."""
    filters = manager._build_remove_filters(default_queryset(manager).using(using))
    return through_queryset(manager, using).filter(filters)


def current_target_ids(manager: Any, using: str) -> Any:
    """The QuerySet of the keys ``set()`` compares with."""
    return manager.using(using).values_list(manager.target_field.target_field.attname, flat=True)


def split_targets(
    manager: Any, old: Iterable[Any], objs: Iterable[Any]
) -> tuple[set[Any], list[Any]]:
    """The keys ``set()`` removes and the objects (or keys) it adds."""
    old_ids = set(old)
    new_objs = []
    for obj in objs:
        fk_val = (
            manager.target_field.get_foreign_related_value(obj)[0]
            if isinstance(obj, manager.model)
            else manager.target_field.get_prep_value(obj)
        )
        if fk_val in old_ids:
            old_ids.remove(fk_val)
        else:
            new_objs.append(obj)
    return old_ids, new_objs

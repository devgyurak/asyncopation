"""``Model.save`` split at its I/O (ADR-0014).

:func:`plan` is the part of ``Model.save`` before ``save_base``; the other functions are the synchronous
stretches of ``save_base``, ``_save_parents`` and ``_save_table`` between two statements, which the
generator in ``asyncopation.writes.save`` calls. The checks of what may not be saved this way (ADR-0014
Decision 2) are here too. No awaits and no I/O.
"""

# Ported from django/db/models/base.py::Model.save, Model.save_base, Model._save_parents, Model._save_table, Model._do_update, Model._do_insert @ 6.1.3
# Ported from django/contrib/auth/base_user.py::AbstractBaseUser.save @ 6.1.3
# Ported from django/db/models/query.py::QuerySet._update, QuerySet._insert @ 6.1.3
# Changes: `save` stops at `save_base` (`plan`), and the alias is asked through a QuerySet's `db`;
# `save_base`, `_save_parents` and `_save_table` are cut at every statement, signal and block, which the
# core yields (`raw` is not ported: only fixtures use it); the order of a new row
# (`order_with_respect_to`) is an aggregation query the core runs; `_update` and `_insert` return the
# query instead of executing it; features are read from the compile-only wrapper.

from __future__ import annotations

import inspect
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any

from django.db.models import (
    ExpressionWrapper,
    IntegerField,
    Max,
    Model,
    QuerySet,
    Value,
)
from django.db.models.expressions import DatabaseDefault  # ty: ignore[missing-module-member] - missing from django-types
from django.db.models.functions import Coalesce
from django.db.models.manager import BaseManager
from django.db.models.query_utils import DeferredAttribute
from django.db.models.sql.subqueries import InsertQuery, UpdateQuery

from asyncopation._django.managers import is_django_copy, manager_definitions
from asyncopation._django.overrides import Own, bypassed, is_async_model, nearest
from asyncopation._django.versions import declares_version, is_marked

__all__ = [
    "SavePlan",
    "TableWrite",
    "Update",
    "after_save",
    "asave_behind_the_mixin",
    "deferred_among",
    "given_options",
    "insert_query",
    "inserted_fields",
    "is_user_save",
    "link_parent",
    "missing_row",
    "next_order_query",
    "order_attnames",
    "own_asave",
    "parent_plan",
    "plan",
    "read_by",
    "refuse_not_a_model",
    "refuse_steps",
    "sync_parent_link",
    "table_write",
    "update_query",
    "updates_row",
    "write_alias",
]


# -- what may not be saved this way (ADR-0014 Decision 2) --------------------------------------------
_DJANGO_SAVE = vars(Model)["save"]
_DJANGO_STEPS = {
    name: vars(Model)[name]
    for name in ("save_base", "_save_parents", "_save_table", "_do_update", "_do_insert")
}
_USER_SAVE = ("django.contrib.auth.base_user", "AbstractBaseUser.save")


def is_user_save(value: Any) -> bool:
    """Whether ``value`` is ``AbstractBaseUser.save`` (told by name: the auth app may not be used)."""
    return (getattr(value, "__module__", None), getattr(value, "__qualname__", None)) == _USER_SAVE


def _own_save(model: Any) -> Own | None:
    """The model's own ``save()``. ``AbstractBaseUser``'s is ported (:func:`after_save`), so it does not
    count, unless another class behind it overrides it too."""
    for position, klass in enumerate(model.__mro__):
        if "save" not in vars(klass):
            continue
        value = vars(klass)["save"]  # `save = None` switches it off, which is an override too
        if value is _DJANGO_SAVE:
            return None
        if not is_user_save(value):
            return Own(position, klass, value)
    return None


def _is_override(own: Own) -> bool:
    """Whether an ``asave()`` ends in the base implementation: marked, or of an ``AsyncModel``."""
    return is_marked(own.value) or is_async_model(own.klass)


def own_asave(model: Any, what: str) -> bool:
    """Whether saving a ``model`` instance is its own ``asave()``'s work. ``NotImplementedError`` when the
    model has code of its own that neither it nor the base implementation would run."""
    save, asave = _own_save(model), nearest(model, "asave")
    if asave is None:
        if save is None:
            return False
        problem = "overrides save(), which asyncopation cannot run on the event loop"
    elif not _is_override(asave):
        problem = "defines an asave() that is not marked as an override for asyncopation"
    elif save is not None and save.position < asave.position:
        problem = "overrides save() below the class whose asave() it inherits"
    elif passed := bypassed(model, "save", stands_for_all=is_marked, is_ported=is_user_save):
        raise NotImplementedError(
            f"{what} of a {model.__name__}: {passed.klass.__name__} overrides save(), and no asave() stands for"
            " it: `super().asave()` would skip it; define `async def asave(self, **kwargs)` there, or do its work"
            " in the model's asave() and decorate that with `@asyncopation.async_override`"
        )
    else:
        return True
    advice = (
        "that calls `await super().asave(**kwargs)`"
        if is_async_model(model)
        else "decorated with `@asyncopation.async_override`, that calls"
        " `await asyncopation.asave_base(self, **kwargs)`"
    )
    raise NotImplementedError(
        f"{what} of a {model.__name__}: the model {problem}, and asyncopation does not skip it; define"
        f" `async def asave(self, **kwargs)` on the model, {advice} for the base implementation"
    )


def asave_behind_the_mixin(model: Any) -> bool:
    """Whether ``AsyncModel.asave()`` hands over to an ``asave()`` of a class behind it, which must be a
    marked override."""
    behind = nearest(model, "asave", behind_the_mixin=True)
    if behind is not None and not _is_override(behind):
        raise NotImplementedError(
            f"asave() of a {model.__name__}: the asave() of {behind.klass.__name__}, which does not derive"
            " from AsyncModel, is not marked as an override for asyncopation; decorate it with"
            " `@asyncopation.async_override`"
        )
    own_asave(model, "asave()")
    return behind is not None


def given_options(options: dict[str, Any]) -> dict[str, Any]:
    """Only what the caller gave: an override may take fewer arguments."""
    return {k: v for k, v in options.items() if v is not None and v is not False}


def refuse_steps(model: Any, what: str) -> None:
    """``NotImplementedError`` for an override of one of the internal steps of Django's ``save()`` that are
    ported: on the model, or on its or a parent's base manager."""
    for name, django_s in _DJANGO_STEPS.items():
        if getattr(model, name) is not django_s:
            raise _step_error(what, model, f"the model overrides {name}()")
    for table in (model._meta.concrete_model, *model._meta.all_parents):
        manager = table._base_manager
        queryset_class = _queryset_class(manager)
        for name in _queryset_steps(table._meta, model._meta.select_on_save):
            if getattr(queryset_class, name) is not vars(QuerySet)[name]:
                raise _step_error(
                    what,
                    model,
                    f"{queryset_class.__qualname__}, the QuerySet class of {table.__name__}'s base"
                    f" manager, overrides {name}()",
                )
            if not name.startswith("_") and declares_version(
                queryset_class.__mro__, name, lambda value, name: value is vars(QuerySet)[name]
            ):
                raise _step_error(
                    what,
                    model,
                    f"{queryset_class.__qualname__}, the QuerySet class of {table.__name__}'s base"
                    f" manager, declares an a{name}(), which a save does not call",
                )
        # Django calls `_insert` on the manager itself.
        definitions = manager_definitions(manager, "_insert")
        if definitions and not is_django_copy(definitions[0], "_insert"):
            raise _step_error(
                what,
                model,
                f"{type(manager).__qualname__}, {table.__name__}'s base manager, overrides _insert()",
            )


def _queryset_steps(meta: Any, select_on_save: bool) -> list[str]:
    """The QuerySet methods Django's ``save()`` calls for the table of ``meta``; ``select_on_save`` is the
    saved model's, for every table."""
    names = ["_insert", "_update"]
    only_a_key = all(f in meta.pk_fields or f.generated for f in meta.local_concrete_fields)
    if only_a_key or select_on_save:
        names.append("exists")
    if meta.order_with_respect_to:
        names.append("aggregate")
    return names


def _queryset_class(manager: Any) -> Any:
    if type(manager).get_queryset is BaseManager.get_queryset:
        return manager._queryset_class
    return type(manager.get_queryset())


def _step_error(what: str, model: Any, problem: str) -> NotImplementedError:
    return NotImplementedError(
        f"{what} of a {model.__name__}: {problem}, a step of Django's save() that asyncopation's port"
        " would bypass"
    )


def refuse_not_a_model(obj: Any, what: str) -> None:
    if not isinstance(obj, Model):
        raise TypeError(f"{what} takes one model instance, not a {type(obj).__name__}")


def after_save(obj: Any) -> None:
    """What ``AbstractBaseUser.save`` does after ``super().save()``."""
    if not any(is_user_save(vars(klass).get("save")) for klass in type(obj).__mro__):
        return
    if obj._password is not None:
        from django.contrib.auth.password_validation import password_changed

        password_changed(obj._password, obj)
        obj._password = None


# -- Model.save --------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SavePlan:
    """The arguments of ``save_base``."""

    using: str
    force_insert: Any
    force_update: bool
    update_fields: frozenset[str] | None


def plan(
    obj: Any, *, force_insert: Any, force_update: bool, using: str | None, update_fields: Any
) -> SavePlan | None:
    """``obj.save(...)`` up to ``save_base``; None when there is nothing to save (``update_fields`` is
    empty)."""
    self = obj
    self._prepare_related_fields_for_save(operation_name="save")

    using = using or write_alias(self.__class__, self)
    if force_insert and (force_update or update_fields):
        raise ValueError("Cannot force both insert and updating in model saving.")

    deferred_non_generated_fields = {
        f.attname
        for f in self._meta.concrete_fields
        if f.attname not in self.__dict__ and f.generated is False
    }
    if update_fields is not None:
        # If update_fields is empty, skip the save. We do also check for no-op saves later on for
        # inheritance cases. This bailout is still needed for skipping signal sending.
        if not update_fields:
            return None

        update_fields = frozenset(update_fields)
        field_names = self._meta._non_pk_concrete_field_names
        not_updatable_fields = update_fields.difference(field_names)

        if not_updatable_fields:
            raise ValueError(
                "The following fields do not exist in this model, are m2m "
                "fields, primary keys, or are non-concrete fields: {}".format(
                    ", ".join(not_updatable_fields)
                )
            )

    # If saving to the same database, and this model is deferred, then automatically do an
    # "update_fields" save on the loaded fields.
    elif (
        not force_insert
        and deferred_non_generated_fields
        and using == self._state.db
        and self._is_pk_set()
    ):
        field_names = set()
        pk_fields = self._meta.pk_fields
        for field in self._meta.concrete_fields:
            if field not in pk_fields and not hasattr(field, "through"):
                field_names.add(field.attname)
        loaded_fields = field_names.difference(deferred_non_generated_fields)
        if loaded_fields:
            update_fields = frozenset(loaded_fields)
    return SavePlan(using, force_insert, force_update, update_fields)


def write_alias(model: Any, obj: Any) -> str:
    """``router.db_for_write(model, instance=obj)``, asked through a QuerySet's ``db``."""
    routed: Any = QuerySet(model=model, hints={"instance": obj})
    routed._for_write = True
    return routed.db


def deferred_among(obj: Any, attnames: Iterable[str]) -> list[str]:
    """Those of ``attnames`` whose read would run Django's deferred-field query on ``obj``. Without a pk
    that read raises or finds the value in the parent chain, and a class attribute that is no
    ``DeferredAttribute`` keeps its value wherever it likes."""
    missing = [
        name
        for name in attnames
        if name not in obj.__dict__
        and isinstance(inspect.getattr_static(type(obj), name, None), DeferredAttribute)
    ]
    return missing if missing and obj._is_pk_set() else []


def read_by(fields: Iterable[Any], *, add: bool) -> list[str]:
    """The attnames ``Field.pre_save(obj, add)`` reads: a date that sets itself is not read."""
    return [
        field.attname
        for field in fields
        if not getattr(field, "auto_now", False)
        and not (add and getattr(field, "auto_now_add", False))
    ]


def parent_plan(save: SavePlan) -> SavePlan:
    """The arguments ``_save_parents`` passes to ``_save_table``: ``force_update`` is not one of them."""
    return replace(save, force_update=False)


# -- _save_parents ------------------------------------------------------------------------------------
def sync_parent_link(obj: Any, parent: Any, field: Any) -> None:
    """Make sure the link fields are synced between parent and self."""
    if (
        field
        and getattr(obj, parent._meta.pk.attname) is None
        and getattr(obj, field.attname) is not None
    ):
        setattr(obj, parent._meta.pk.attname, getattr(obj, field.attname))


def link_parent(obj: Any, parent: Any, field: Any) -> None:
    """Set the parent's PK value to self."""
    if field:
        setattr(obj, field.attname, obj._get_pk_val(parent._meta))
        # Since we didn't have an instance of the parent handy set attname directly, bypassing the
        # descriptor. Invalidate the related object cache, in case it's been accidentally populated. A
        # fresh instance will be re-built from the database if necessary.
        if field.is_cached(obj):
            field.delete_cached_value(obj)


# -- _save_table --------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class TableWrite:
    """What ``_save_table`` decides before its first statement."""

    model: Any
    fields: tuple[Any, ...]  # non_pks_non_generated
    pk_set: bool
    try_update: bool


@dataclass(frozen=True, slots=True)
class Update:
    """One ``_do_update``: ``values`` may be empty (then only the row's existence is asked)."""

    filtered: Any
    values: list[tuple[Any, None, Any]]
    returning_fields: list[Any]
    forced: bool


def table_write(obj: Any, model: Any, save: SavePlan, *, force_insert: bool) -> TableWrite:
    """The start of ``_save_table``: the fields, the pk default, and UPDATE or INSERT."""
    self, update_fields, force_update = obj, save.update_fields, save.force_update
    meta = model._meta
    pk_fields = meta.pk_fields
    non_pks_non_generated = [
        f for f in meta.local_concrete_fields if f not in pk_fields and not f.generated
    ]
    if update_fields:
        non_pks_non_generated = [
            f
            for f in non_pks_non_generated
            if f.name in update_fields or f.attname in update_fields
        ]

    if not self._is_pk_set(meta) and not isinstance(
        getattr(self, meta.pk.attname), DatabaseDefault
    ):
        pk_val = meta.pk.get_pk_value_on_save(self)
        setattr(self, meta.pk.attname, pk_val)
    pk_set = self._is_pk_set(meta)
    if not pk_set and (force_update or update_fields):
        raise ValueError("Cannot force an update in save() with no primary key.")
    # Skip an UPDATE when adding an instance and primary key has a default.
    if (
        not force_insert
        and not force_update
        and self._state.adding
        and all(f.has_default() or f.has_db_default() for f in meta.pk_fields)
    ):
        force_insert = True
    return TableWrite(model, tuple(non_pks_non_generated), pk_set, pk_set and not force_insert)


def updates_row(obj: Any, table: TableWrite, save: SavePlan) -> Update:
    """The UPDATE that ``_save_table`` tries first."""
    meta = table.model._meta
    base_qs = table.model._base_manager.using(save.using)
    values = [(f, None, f.pre_save(obj, False)) for f in table.fields]
    forced_update = bool(save.update_fields or save.force_update)
    pk_val = obj._get_pk_val(meta)
    returning_fields = [
        f
        for f in meta.local_concrete_fields
        if f.generated and f.referenced_fields.intersection(table.fields)
    ]
    for field, _model, value in values:
        if (save.update_fields is None or field.name in save.update_fields) and hasattr(
            value, "resolve_expression"
        ):
            returning_fields.append(field)
    return Update(base_qs.filter(pk=pk_val), values, returning_fields, forced_update)


def update_query(update: Update) -> Any:
    """``filtered._update(values, returning_fields)`` up to its compiler."""
    self = update.filtered
    if self.query.is_sliced:
        raise TypeError("Cannot update a query once a slice has been taken.")
    query = self.query.chain(UpdateQuery)
    query.add_update_fields(update.values)
    # Clear any annotations so that they won't be present in subqueries.
    query.annotations = {}
    return query


def missing_row(obj: Any, save: SavePlan) -> Exception | None:
    """The error of an UPDATE that matched no row; None when an INSERT follows."""
    if save.force_update:
        return obj.NotUpdated("Forced update did not affect any rows.")
    if save.update_fields:
        return obj.NotUpdated("Save with update_fields did not affect any rows.")
    return None


def order_attnames(model: Any) -> list[str]:
    """What ``next_order_query`` reads on the instance."""
    ordered = model._meta.order_with_respect_to
    if not ordered:
        return []
    if isinstance(getattr(ordered, "ct_field", None), str):  # a generic foreign key
        return [model._meta.get_field(ordered.fk_field).attname, ordered.ct_field_attname]
    return [ordered.attname]


def next_order_query(obj: Any, model: Any, using: str) -> tuple[Any, dict[str, Any]] | None:
    """``(QuerySet, the aggregate)`` of the next ``_order`` of an ``order_with_respect_to`` model."""
    if not model._meta.order_with_respect_to:
        return None
    # If this is a model with an order_with_respect_to autopopulate the _order field
    field = model._meta.order_with_respect_to
    filter_args = field.get_filter_kwargs_for_object(obj)
    queryset = model._base_manager.using(using).filter(**filter_args)
    return queryset, {
        "_order__max": Coalesce(
            ExpressionWrapper(Max("_order") + Value(1), output_field=IntegerField()),
            Value(0),
        )
    }


def inserted_fields(table: TableWrite) -> list[Any]:
    """The fields ``_save_table`` gives to ``_do_insert``."""
    meta = table.model._meta
    return [
        f
        for f in meta.local_concrete_fields
        if not f.generated and (table.pk_set or f is not meta.auto_field)
    ]


def insert_query(obj: Any, table: TableWrite, using: str) -> tuple[Any, list[Any]]:
    """The ``InsertQuery`` of ``_do_insert`` and its returning fields. Runs inside ``compile_scope`` of
    ``using`` (it reads a feature)."""
    self, meta = obj, table.model._meta
    query = InsertQuery(table.model)
    insert_fields = inserted_fields(table)
    returning_fields = list(meta.db_returning_fields)
    features = query.get_compiler(using).connection.features
    can_return_columns_from_insert = features.can_return_columns_from_insert
    for field in insert_fields:
        value = field.pre_save(self, add=True)
        if hasattr(value, "resolve_expression"):
            if field not in returning_fields:
                returning_fields.append(field)
        elif (
            field.db_returning
            and not can_return_columns_from_insert
            and not (table.pk_set and field is meta.auto_field)
        ):
            returning_fields.remove(field)
    query.insert_values(insert_fields, [self], raw=False)
    return query, returning_fields

"""The entry functions of ``asave(obj)`` and of the write methods of ``aq(qs)`` (ADR-0014).

Each checks what it refuses when it is called and returns the coroutine that does the work.
"""

# Ported from django/db/models/query.py::QuerySet.create, QuerySet.bulk_create, QuerySet.get_or_create, QuerySet.update_or_create @ 6.1.3
# Changes: a model's own `asave()` is called for its `save()`; the refusals of ADR-0014 Decision 2; the
# statements are the cores'; `transaction.atomic` is `async_atomic`; the alias is resolved once per call.

from __future__ import annotations

import sys
from collections.abc import Callable, Coroutine, Iterable
from typing import Any

from django.db import IntegrityError

from asyncopation._django import create as dc
from asyncopation._django import query as dq
from asyncopation._django import save as ds
from asyncopation._django import update as dupdate
from asyncopation._django.overrides import next_twin
from asyncopation._django.versions import caller_of, goes_on
from asyncopation.engine.read import evaluate_get
from asyncopation.engine.runner import run_core, run_scopeless_core
from asyncopation.engine.write import update_queryset_core
from asyncopation.transaction import async_atomic
from asyncopation.writes.bulk import (
    insert_all_core,
    prepare_core,
    prepare_updates_core,
    update_all_core,
)
from asyncopation.writes.save import save_core

__all__ = [
    "asave",
    "asave_base",
    "asave_port",
    "bulk_create",
    "bulk_update",
    "check_create",
    "create",
    "get_or_create",
    "refuse_model",
    "update",
    "update_or_create",
]


def asave(
    obj: Any,
    *,
    force_insert: bool | tuple[Any, ...] = False,
    force_update: bool = False,
    using: str | None = None,
    update_fields: Iterable[str] | None = None,
) -> Coroutine[Any, Any, None]:
    """Save the model instance ``obj``, as ``obj.save()`` with the same arguments: an UPDATE or an
    INSERT per table, ``pre_save`` / ``post_save`` with ``Signal.asend``. Not to be confused with Django's
    ``obj.asave()``, which saves on Django's own connection and raises ``TransactionEscapeError`` inside an
    ``async_atomic`` block.

    A model that overrides ``save()`` needs its async twin, an ``asave()`` decorated with
    :func:`asyncopation.async_override`, which this function then calls; without one it raises
    ``NotImplementedError`` when called, before the coroutine exists."""
    ds.refuse_not_a_model(obj, "asave()")
    if ds.own_asave(type(obj), "asave()"):
        given = {
            "force_insert": force_insert,
            "force_update": force_update,
            "using": using,
            "update_fields": update_fields,
        }
        return obj.asave(**ds.given_options(given))
    ds.refuse_steps(type(obj), "asave()")
    return _save(
        obj,
        force_insert=force_insert,
        force_update=force_update,
        using=using,
        update_fields=update_fields,
    )


def asave_base(
    obj: Any,
    *,
    force_insert: bool | tuple[Any, ...] = False,
    force_update: bool = False,
    using: str | None = None,
    update_fields: Iterable[str] | None = None,
    behind: type | None = None,
) -> Coroutine[Any, Any, None]:
    """The base implementation of :func:`asave`, for a model's own ``asave()`` to call where its
    ``save()`` calls ``super().save()``: the ``asave()`` of the next class behind the one the call is written in,
    or else Asyncopation's. ``behind`` names that class for a call from outside of the model's classes. Everyone
    else calls ``asave(obj)``, which runs the override."""
    ds.refuse_not_a_model(obj, "asave_base()")
    given = {
        "force_insert": force_insert,
        "force_update": force_update,
        "using": using,
        "update_fields": update_fields,
    }
    parent = next_twin(
        type(obj),
        "save",
        caller_of(sys._getframe(1), type(obj).__mro__, behind),
        is_ported=ds.is_user_save,
    )
    if parent is not None:
        return goes_on(parent, obj).asave(**ds.given_options(given))
    return asave_port(obj, **given)


def asave_port(
    obj: Any, *, force_insert: Any, force_update: bool, using: str | None, update_fields: Any
) -> Coroutine[Any, Any, None]:
    """The port of ``Model.save``, behind every ``asave()`` of the model: ``AsyncModel.asave()`` ends here."""
    ds.refuse_steps(type(obj), "asave_base()")
    return _save(
        obj,
        force_insert=force_insert,
        force_update=force_update,
        using=using,
        update_fields=update_fields,
    )


async def _save(
    obj: Any, *, force_insert: Any, force_update: bool, using: str | None, update_fields: Any
) -> None:
    save = ds.plan(
        obj,
        force_insert=force_insert,
        force_update=force_update,
        using=using,
        update_fields=update_fields,
    )
    if save is not None:
        await run_core(save_core(obj, save), save.using)
    ds.after_save(obj)


async def _call_version(
    manager: Any,
    queryset: Any,
    version: dc.Version,
    name: str,
    args: tuple[Any, ...] = (),
    kwargs: dict[str, Any] | None = None,
    options: dict[str, Any] | None = None,
) -> Any:
    """Await the project's own ``a<name>()`` (ADR-0023); a related manager adds its relation to ``kwargs`` first.
    ``options`` are passed on when they were given."""
    kwargs = {} if kwargs is None else kwargs
    using = None
    if manager is not None and dc.adds_relation(manager, name):
        _, using = dc.create_target(manager, queryset, kwargs, drop_prefetched=name == "create")
    target = dc.version_target(manager, queryset, version, using)
    return await getattr(target, f"a{name}")(*args, **ds.given_options(options or {}), **kwargs)


def create(
    manager: Any, queryset: Any, fetch_mode: Any, kwargs: dict[str, Any], base: Any = None
) -> Coroutine[Any, Any, Any]:
    """``queryset.create(**kwargs)``, or the ``create`` of the ``manager`` it came from."""
    version, own_asave = check_create(manager, queryset, "create", base)
    if version is not None:
        return _call_version(manager, queryset, version, "create", kwargs=kwargs)
    return _create(manager, queryset, fetch_mode, kwargs, own_asave=own_asave)


def check_create(
    manager: Any, queryset: Any, name: str, base: Any = None
) -> tuple[dc.Version | None, bool]:
    """The refusals of a method that creates objects: whose version of it runs, and, when none does, whether
    the model has its own ``asave()``."""
    version = dc.version_layer(manager, queryset, name, base=base)
    return version, version is None and refuse_model(queryset.model, f"a{name}()")


def refuse_model(model: Any, what: str) -> bool:
    """What ``asave()`` refuses of ``model``, for the method ``what`` that calls it; whether the model has
    its own ``asave()``."""
    own_asave = ds.own_asave(model, what)
    if not own_asave:
        ds.refuse_steps(model, what)
    return own_asave


async def _create(
    manager: Any, queryset: Any, fetch_mode: Any, kwargs: dict[str, Any], *, own_asave: bool
) -> Any:
    model, using = dc.create_target(manager, queryset, kwargs, drop_prefetched=True)
    return await _create_on(model, using, fetch_mode, kwargs, own_asave=own_asave)


async def _create_on(
    model: Any, using: str, fetch_mode: Any, kwargs: dict[str, Any], *, own_asave: bool
) -> Any:
    obj = dc.new_instance(model, kwargs)
    if own_asave:
        await obj.asave(force_insert=True, using=using)
    else:
        await _save(obj, force_insert=True, force_update=False, using=using, update_fields=None)
    obj._state.fetch_mode = fetch_mode
    return obj


def get_or_create(
    manager: Any,
    queryset: Any,
    fetch_mode: Any,
    defaults: Any,
    kwargs: dict[str, Any],
    base: Any = None,
) -> Coroutine[Any, Any, tuple[Any, bool]]:
    """``queryset.get_or_create(defaults, **kwargs)``, or that of the ``manager`` it came from."""
    version, own_asave = check_create(manager, queryset, "get_or_create", base)
    if version is not None:
        options = {"defaults": defaults}
        return _call_version(
            manager, queryset, version, "get_or_create", kwargs=kwargs, options=options
        )
    return _get_or_create(manager, queryset, fetch_mode, defaults, kwargs, own_asave=own_asave)


async def _get_or_create(
    manager: Any,
    queryset: Any,
    fetch_mode: Any,
    defaults: Any,
    kwargs: dict[str, Any],
    *,
    own_asave: bool,
) -> tuple[Any, bool]:
    # The get() needs to be targeted at the write database in order to avoid potential transaction
    # consistency problems.
    _, using = dc.create_target(manager, queryset, kwargs, drop_prefetched=False)
    lookup = queryset.using(using)
    # Django reads through the QuerySet itself: a pending `_next_is_sticky()` is for its `get()`.
    dq.copy_filter_sticky(lookup, queryset)
    return await _get_or_create_on(lookup, using, fetch_mode, defaults, kwargs, own_asave=own_asave)


async def _get_or_create_on(
    queryset: Any,
    using: str,
    fetch_mode: Any,
    defaults: Any,
    kwargs: dict[str, Any],
    *,
    own_asave: bool,
) -> tuple[Any, bool]:
    model = queryset.model
    own_get = dc.queryset_version(queryset, "get", inner_read=True)
    try:
        if own_get:
            return await queryset.aget(**kwargs), False
        return await evaluate_get(queryset, (), kwargs), False
    except model.DoesNotExist:
        params = queryset._extract_model_params(defaults, **kwargs)
        # Try to create an object using passed params.
        try:
            async with async_atomic(using):
                params = dict(dc.resolve_callables(params))
                if dc.queryset_version(queryset, "create"):
                    obj = await queryset.acreate(**params)
                else:
                    obj = await _create_on(model, using, fetch_mode, params, own_asave=own_asave)
            return obj, True
        except IntegrityError:
            try:
                if own_get:
                    return await queryset.aget(**kwargs), False
                return await evaluate_get(queryset, (), kwargs), False
            except model.DoesNotExist:
                pass
            raise


def update_or_create(
    manager: Any,
    queryset: Any,
    fetch_mode: Any,
    defaults: Any,
    create_defaults: Any,
    kwargs: dict[str, Any],
    base: Any = None,
) -> Coroutine[Any, Any, tuple[Any, bool]]:
    """``queryset.update_or_create(defaults, create_defaults, **kwargs)``, or that of the ``manager`` it
    came from."""
    version, own_asave = check_create(manager, queryset, "update_or_create", base)
    if version is not None:
        options = {"defaults": defaults, "create_defaults": create_defaults}
        return _call_version(
            manager, queryset, version, "update_or_create", kwargs=kwargs, options=options
        )
    return _update_or_create(
        manager, queryset, fetch_mode, defaults, create_defaults, kwargs, own_asave=own_asave
    )


async def _update_or_create(
    manager: Any,
    queryset: Any,
    fetch_mode: Any,
    defaults: Any,
    create_defaults: Any,
    kwargs: dict[str, Any],
    *,
    own_asave: bool,
) -> tuple[Any, bool]:
    update_defaults = defaults or {}
    if create_defaults is None:
        create_defaults = update_defaults
    _, using = dc.create_target(manager, queryset, kwargs, drop_prefetched=False)
    async with async_atomic(using):
        # Lock the row so that a concurrent update is blocked until update_or_create() has performed its
        # save.
        locked = queryset.using(using).select_for_update()
        if dc.queryset_version(locked, "get_or_create"):
            obj, created = await locked.aget_or_create(create_defaults, **kwargs)
        else:
            obj, created = await _get_or_create_on(
                locked, using, fetch_mode, create_defaults, kwargs, own_asave=own_asave
            )
        if created:
            return obj, created
        for name, value in dc.resolve_callables(update_defaults):
            setattr(obj, name, value)
        update_fields = dc.update_or_create_fields(queryset.model, update_defaults)
        await asave(obj, using=using, update_fields=update_fields)
    return obj, False


def update(
    manager: Any,
    queryset: Any,
    values: dict[str, Any],
    updated: Callable[[], None],
    base: Any = None,
) -> Coroutine[Any, Any, int]:
    """``queryset.update(**values)``; ``updated`` is called after it."""
    version = dc.version_layer(manager, queryset, "update", base=base)
    if version is not None:
        return _update_with(manager, queryset, version, values, updated)
    return _update(queryset, values, updated)


async def _update_with(
    manager: Any,
    queryset: Any,
    version: dc.Version,
    values: dict[str, Any],
    updated: Callable[[], None],
) -> Any:
    rows = await dc.version_target(manager, queryset, version, None).aupdate(**values)
    dupdate.clear_result_cache(queryset)  # the version may have worked on a clone
    updated()
    return rows


async def _update(queryset: Any, values: dict[str, Any], updated: Callable[[], None]) -> int:
    using = dupdate.update_alias(queryset)
    rows = await run_core(update_queryset_core(queryset, values, using), using)
    updated()
    return rows


def bulk_update(
    manager: Any, queryset: Any, objs: Any, fields: Any, batch_size: int | None, base: Any = None
) -> Coroutine[Any, Any, int]:
    """``queryset.bulk_update(objs, fields, batch_size)``."""
    version = dc.version_layer(manager, queryset, "bulk_update", base=base)
    if version is not None:
        options = {"batch_size": batch_size}
        return _call_version(
            manager, queryset, version, "bulk_update", (objs, fields), options=options
        )
    return _bulk_update(queryset, objs, fields, batch_size)


async def _bulk_update(queryset: Any, objs: Any, fields: Any, batch_size: int | None) -> int:
    bulk = dupdate.prepare_bulk_update(queryset, objs, fields, batch_size)
    if bulk is None:
        return 0
    updates = await run_scopeless_core(prepare_updates_core(bulk))
    return await run_core(update_all_core(bulk, updates), bulk.using)


def bulk_create(
    manager: Any,
    queryset: Any,
    objs: Any,
    *,
    batch_size: int | None,
    ignore_conflicts: bool,
    update_conflicts: bool,
    update_fields: Any,
    unique_fields: Any,
    base: Any = None,
) -> Coroutine[Any, Any, Any]:
    """``queryset.bulk_create(objs, ...)``."""
    version = dc.version_layer(manager, queryset, "bulk_create", base=base)
    if version is not None:
        options = {
            "batch_size": batch_size,
            "ignore_conflicts": ignore_conflicts,
            "update_conflicts": update_conflicts,
            "update_fields": update_fields,
            "unique_fields": unique_fields,
        }
        return _call_version(manager, queryset, version, "bulk_create", (objs,), options=options)
    return _bulk_create(
        queryset, objs, batch_size, ignore_conflicts, update_conflicts, update_fields, unique_fields
    )


async def _bulk_create(
    queryset: Any,
    objs: Any,
    batch_size: int | None,
    ignore_conflicts: bool,
    update_conflicts: bool,
    update_fields: Any,
    unique_fields: Any,
) -> Any:
    dc.check_bulk_create(queryset.model, batch_size)
    if not objs:
        return objs
    bulk = dc.prepare_bulk_create(queryset, batch_size, update_fields, unique_fields)
    objs = list(objs)
    await run_scopeless_core(
        prepare_core(
            bulk, objs, ignore_conflicts=ignore_conflicts, update_conflicts=update_conflicts
        )
    )
    await run_core(insert_all_core(bulk), bulk.using)
    return objs

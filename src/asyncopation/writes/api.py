"""The entry functions of ``asave(obj)``, ``acreate()`` and ``abulk_create()`` (ADR-0014).

Each checks what it refuses when it is called and returns the coroutine that does the work.
"""

# Ported from django/db/models/query.py::QuerySet.create, QuerySet.bulk_create @ 6.1.3
# Changes: a model's own `asave()` is called for its `save()`; the refusals of ADR-0014 Decision 2; the
# statements are the cores'.

from __future__ import annotations

import inspect
from collections.abc import Callable, Coroutine, Iterable
from typing import Any

from asyncopation._django import create as dc
from asyncopation._django import save as ds
from asyncopation.engine.deferred import load_keys_core
from asyncopation.engine.runner import run_core, run_scopeless_core
from asyncopation.writes.bulk import insert_all_core, prepare_core
from asyncopation.writes.save import save_core

__all__ = ["asave", "asave_base", "asave_override", "bulk_create", "create"]


def asave(
    obj: Any,
    *,
    force_insert: bool | tuple[Any, ...] = False,
    force_update: bool = False,
    using: str | None = None,
    update_fields: Iterable[str] | None = None,
) -> Coroutine[Any, Any, None]:
    """Save the model instance ``obj``, as ``obj.save()`` with the same arguments: an UPDATE or an
    INSERT per table, ``pre_save`` / ``post_save`` with ``Signal.asend``.

    A model that overrides ``save()`` needs its async twin, an ``asave()`` decorated with
    :func:`asave_override`, which this function then calls; without one it raises
    ``NotImplementedError`` when called, before the coroutine exists."""
    ds.refuse_not_a_model(obj, "asave()")
    if ds.own_asave(type(obj), "asave()"):
        given = {
            "force_insert": force_insert,
            "force_update": force_update,
            "using": using,
            "update_fields": update_fields,
        }
        # Only what the caller gave: an override may take fewer arguments.
        return obj.asave(**{k: v for k, v in given.items() if v is not None and v is not False})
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
) -> Coroutine[Any, Any, None]:
    """The base implementation of :func:`asave`, for a model's own ``asave()`` to call where its
    ``save()`` calls ``super().save()``. Everyone else calls ``asave(obj)``, which runs the override."""
    ds.refuse_not_a_model(obj, "asave_base()")
    ds.own_asave(type(obj), "asave_base()")
    ds.refuse_steps(type(obj), "asave_base()")
    return _save(
        obj,
        force_insert=force_insert,
        force_update=force_update,
        using=using,
        update_fields=update_fields,
    )


def asave_override[F: Callable[..., Coroutine[Any, Any, None]]](method: F) -> F:
    """Mark a model's ``async def asave(self, **kwargs)`` as the async twin of its ``save()``::

        class Article(models.Model):
            @asyncopation.asave_override
            async def asave(self, **kwargs):
                self.slug = slugify(self.title)
                await asyncopation.asave_base(self, **kwargs)

    ``asave(obj)`` and ``acreate()`` call it. It must not call ``super().asave()`` unless that is another
    marked override: Django's ``Model.asave`` saves in a thread, on Django's own connection."""
    if not inspect.iscoroutinefunction(method):
        raise TypeError("asave_override decorates an `async def asave(self, ...)` method")
    ds.mark_override(method)
    return method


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
        if ds.deferred_attname(obj, save) is not None:
            # Django reads each one through the instance's fetch mode when it builds the statement.
            await run_scopeless_core(
                load_keys_core([obj], lambda instance: ds.deferred_attname(instance, save), "save")
            )
        await run_core(save_core(obj, save), save.using)
    ds.after_save(obj)


def create(
    manager: Any, queryset: Any, fetch_mode: Any, kwargs: dict[str, Any]
) -> Coroutine[Any, Any, Any]:
    """``queryset.create(**kwargs)``, or the ``create`` of the ``manager`` it came from."""
    dc.refuse_overrides(manager, queryset, "create")
    own_asave = ds.own_asave(queryset.model, "acreate()")
    if not own_asave:
        ds.refuse_steps(queryset.model, "acreate()")
    return _create(manager, queryset, fetch_mode, kwargs, own_asave=own_asave)


async def _create(
    manager: Any, queryset: Any, fetch_mode: Any, kwargs: dict[str, Any], *, own_asave: bool
) -> Any:
    model, using = dc.create_target(manager, queryset, kwargs)
    obj = dc.new_instance(model, kwargs)
    if own_asave:
        await obj.asave(force_insert=True, using=using)
    else:
        await _save(obj, force_insert=True, force_update=False, using=using, update_fields=None)
    obj._state.fetch_mode = fetch_mode
    return obj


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
) -> Coroutine[Any, Any, Any]:
    """``queryset.bulk_create(objs, ...)``."""
    dc.refuse_overrides(manager, queryset, "bulk_create")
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

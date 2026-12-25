"""The writes of the managers of a reverse foreign key and of a generic relation (ADR-0021 Decisions 2, 3
and 5).

Each entry function checks what it refuses and answers the call that does the work.
"""

# Ported from django/db/models/fields/related_descriptors.py::create_reverse_many_to_one_manager.RelatedManager.add, create_reverse_many_to_one_manager.RelatedManager.remove, create_reverse_many_to_one_manager.RelatedManager.clear, create_reverse_many_to_one_manager.RelatedManager._clear, create_reverse_many_to_one_manager.RelatedManager.set @ 6.1.3
# Ported from django/contrib/contenttypes/fields.py::create_generic_related_manager.GenericRelatedObjectManager.add, create_generic_related_manager.GenericRelatedObjectManager.remove, create_generic_related_manager.GenericRelatedObjectManager.clear, create_generic_related_manager.GenericRelatedObjectManager._clear, create_generic_related_manager.GenericRelatedObjectManager.set @ 6.1.3
# Changes: `transaction.atomic` is `async_atomic`; `update()`, `delete()`, `obj.save()` and `obj.delete()` are
# asyncopation's; the synchronous stretches are in `_django.relations`; the alias is resolved once per call.

from __future__ import annotations

from collections.abc import Iterable
from functools import partial
from typing import Any

from asyncopation._django import query as dq
from asyncopation._django import relations as dr
from asyncopation.deletion.api import adelete, delete_queryset, refuse_own_delete
from asyncopation.engine.evaluate import evaluate_list
from asyncopation.relations.common import Write, evaluated, load_keys, refuse_queryset
from asyncopation.transaction import async_atomic
from asyncopation.writes import api as writes

__all__ = ["aadd", "aclear", "acreate", "aget_or_create", "aremove", "aset", "aupdate_or_create"]


def _refuse_adding(manager: Any, name: str, *, bulk: bool) -> None:
    if bulk:
        refuse_queryset(dr.base_queryset(manager), "update", f"{name}() of a related manager")
    else:
        writes.refuse_model(manager.model, f"{name}(bulk=False)")


def _refuse_removing(manager: Any, name: str, *, bulk: bool, clears: bool) -> None:
    """``clear()`` drops a prefetched result first, so its statement is that of the model's own manager;
    ``remove()`` filters the prefetched QuerySet, which may be of another class."""
    generic = dr.manager_kind(manager) == dr.GENERIC
    if bulk:
        step = "delete" if generic else "update"
        rows = dr.default_queryset(manager) if clears else manager.all()
        refuse_queryset(rows, step, f"{name}() of a related manager")
    elif generic:
        refuse_own_delete(manager.model, f"{name}(bulk=False)")
    else:
        writes.refuse_model(manager.model, f"{name}(bulk=False)")


def _refuse_saving(manager: Any, objs: Iterable[Any], name: str) -> None:
    """The same for the given objects, which may be of a subclass or a proxy of the model."""
    for model in {type(obj) for obj in objs} - {manager.model}:
        if issubclass(model, manager.model):  # else: Django's TypeError, when its turn comes
            writes.refuse_model(model, f"{name}(bulk=False)")


def aadd(manager: Any, *objs: Any, bulk: bool = True) -> Write[None]:
    _refuse_adding(manager, "aadd", bulk=bulk)
    if not bulk:
        _refuse_saving(manager, objs, "aadd")
    return partial(_add, manager, objs, bulk=bulk)


async def _add(manager: Any, objs: Iterable[Any], using: str | None = None, *, bulk: bool) -> None:
    dr.check_owner(manager)
    dr.forget_prefetched(manager)
    using = using or dr.relation_alias(manager)
    if bulk:
        rows = dr.rows_of(manager, objs, using)
        await writes.update(None, rows, dr.owner_values(manager), _nothing)
        return
    async with async_atomic(using, savepoint=False):
        for obj in objs:
            dr.assign_owner(manager, obj)
            await writes.asave(obj)


def _nothing() -> None:
    pass


def aremove(manager: Any, *objs: Any, bulk: bool = True) -> Write[None]:
    _refuse_removing(manager, "aremove", bulk=bulk, clears=False)
    return partial(_remove, manager, objs, bulk=bulk)


async def _remove(
    manager: Any, objs: tuple[Any, ...], using: str | None = None, *, bulk: bool
) -> None:
    if not objs:
        return
    dr.check_owner(manager)
    await load_keys(manager, objs, "aremove")
    await _clear_rows(manager, dr.related_among(manager, objs), using, bulk=bulk)


def aclear(manager: Any, *, bulk: bool = True) -> Write[None]:
    _refuse_removing(manager, "aclear", bulk=bulk, clears=True)
    return partial(_clear, manager, bulk=bulk)


async def _clear(manager: Any, using: str | None = None, *, bulk: bool) -> None:
    dr.check_owner(manager)
    await _clear_rows(manager, manager, using, bulk=bulk)


async def _clear_rows(manager: Any, source: Any, using: str | None, *, bulk: bool) -> None:
    """``_clear``: a reverse foreign key becomes NULL, the rows of a generic relation are deleted."""
    dr.forget_prefetched(manager)
    using = using or dr.relation_alias(manager)
    rows = source.using(using)
    generic = dr.manager_kind(manager) == dr.GENERIC
    if bulk and generic:
        await delete_queryset(rows)
    elif bulk:
        await writes.update(None, rows, dr.none_values(manager), _nothing)
    else:
        async with async_atomic(using, savepoint=False):
            for obj in await evaluate_list(dq.raise_on_fetch(rows)):
                if generic:
                    await adelete(obj)
                else:
                    dr.assign_none(manager, obj)
                    await writes.asave(obj, update_fields=[manager.field.name])


def aset(
    manager: Any, objs: Iterable[Any], *, bulk: bool = True, clear: bool = False
) -> Write[None]:
    generic = dr.manager_kind(manager) == dr.GENERIC
    removes = generic or manager.field.null
    _refuse_adding(manager, "aset", bulk=bulk)
    if removes:
        # The generic manager always removes with one DELETE, whatever `bulk` is.
        _refuse_removing(manager, "aset", bulk=bulk or generic, clears=clear)
    return partial(_set, manager, objs, bulk=bulk, clear=clear, removes=removes, generic=generic)


async def _set(
    manager: Any, objs: Iterable[Any], *, bulk: bool, clear: bool, removes: bool, generic: bool
) -> None:
    dr.check_owner(manager)
    # Force evaluation of `objs` in case it's a queryset whose value could be affected by `clear()`.
    objs = await evaluated(objs)
    if not bulk:
        _refuse_saving(manager, objs, "aset")
    using = dr.relation_alias(manager)
    if not removes:
        await _add(manager, objs, using, bulk=bulk)
        return
    async with async_atomic(using, savepoint=False):
        if clear:
            await _clear(manager, using, bulk=bulk or generic)
            await _add(manager, objs, using, bulk=bulk)
            return
        old = await evaluate_list(dq.raise_on_fetch(dr.current_objects(manager, using)))
        old_objs, new_objs = dr.split_objects(old, objs)
        await _remove(manager, tuple(old_objs), using, bulk=bulk or generic)
        await _add(manager, new_objs, using, bulk=bulk)


# -- creating: the relation is one of the object's fields, which `writes.api` sets ---------------------------
def acreate(manager: Any, queryset: Any, fetch_mode: Any, kwargs: dict[str, Any]) -> Write[Any]:
    writes.check_create(manager, queryset, "create")
    return partial(writes.create, manager, queryset, fetch_mode, kwargs)


def aget_or_create(
    manager: Any, queryset: Any, fetch_mode: Any, defaults: Any, kwargs: dict[str, Any]
) -> Write[tuple[Any, bool]]:
    writes.check_create(manager, queryset, "get_or_create")
    return partial(writes.get_or_create, manager, queryset, fetch_mode, defaults, kwargs)


def aupdate_or_create(
    manager: Any,
    queryset: Any,
    fetch_mode: Any,
    defaults: Any,
    create_defaults: Any,
    kwargs: dict[str, Any],
) -> Write[tuple[Any, bool]]:
    writes.check_create(manager, queryset, "update_or_create")
    return partial(
        writes.update_or_create, manager, queryset, fetch_mode, defaults, create_defaults, kwargs
    )

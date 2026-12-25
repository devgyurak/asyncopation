"""The many-to-many manager's writes (ADR-0021 Decisions 2 to 4).

Each entry function checks what it refuses and answers the call that does the work.
"""

# Ported from django/db/models/fields/related_descriptors.py::create_forward_many_to_many_manager.ManyRelatedManager.add, create_forward_many_to_many_manager.ManyRelatedManager._add_base, create_forward_many_to_many_manager.ManyRelatedManager._add_items, create_forward_many_to_many_manager.ManyRelatedManager.remove, create_forward_many_to_many_manager.ManyRelatedManager._remove_base, create_forward_many_to_many_manager.ManyRelatedManager._remove_items, create_forward_many_to_many_manager.ManyRelatedManager.clear, create_forward_many_to_many_manager.ManyRelatedManager._clear_base, create_forward_many_to_many_manager.ManyRelatedManager.set, create_forward_many_to_many_manager.ManyRelatedManager.set_base, create_forward_many_to_many_manager.ManyRelatedManager.create, create_forward_many_to_many_manager.ManyRelatedManager.get_or_create, create_forward_many_to_many_manager.ManyRelatedManager.update_or_create @ 6.1.3
# Changes: `transaction.atomic` is `async_atomic`, `m2m_changed.send` a `SendSignal`; the rows of the
# through table are inserted by `writes.api.bulk_create` and deleted by `deletion.api.delete_queryset`; the
# synchronous stretches are in `_django.relations`; the alias is resolved once per call; there is no `raw`,
# and the inner `transaction.atomic(savepoint=False)` of `_add_items`, which changes nothing in a transaction, is left out.

from __future__ import annotations

from collections.abc import Iterable
from functools import partial
from typing import Any

from asyncopation._django import create as dc
from asyncopation._django import relations as dr
from asyncopation.deletion.api import delete_queryset
from asyncopation.engine.evaluate import evaluate_list
from asyncopation.engine.runner import Core, InScope, SendSignal, run_core, run_scopeless_core
from asyncopation.relations.common import Write, evaluated, load_keys, refuse_queryset
from asyncopation.transaction import async_atomic
from asyncopation.writes import api as writes

__all__ = ["aadd", "aclear", "acreate", "aget_or_create", "aremove", "aset", "aupdate_or_create"]


def _refuse(manager: Any, name: str, *steps: str) -> None:
    for step in steps:
        refuse_queryset(dr.through_queryset(manager), step, f"{name}() of a many-to-many manager")


# -- the relation ----------------------------------------------------------------------------------------------
def aadd(manager: Any, *objs: Any, through_defaults: Any = None) -> Write[None]:
    _refuse(manager, "aadd", "bulk_create")
    return partial(_add, manager, objs, through_defaults)


async def _add(manager: Any, objs: tuple[Any, ...], through_defaults: Any) -> None:
    dr.forget_prefetched(manager)
    await _add_base(manager, objs, through_defaults, dr.relation_alias(manager))


def aremove(manager: Any, *objs: Any) -> Write[None]:
    _refuse(manager, "aremove", "delete")
    return partial(_remove, manager, objs)


async def _remove(manager: Any, objs: tuple[Any, ...]) -> None:
    dr.forget_prefetched(manager)
    await _remove_items(manager, objs, dr.relation_alias(manager))


def aclear(manager: Any) -> Write[None]:
    _refuse(manager, "aclear", "delete")
    return partial(_clear, manager)


async def _clear(manager: Any) -> None:
    dr.forget_prefetched(manager)
    await _clear_base(manager, dr.relation_alias(manager))


def aset(
    manager: Any, objs: Iterable[Any], *, clear: bool = False, through_defaults: Any = None
) -> Write[None]:
    _refuse(manager, "aset", "bulk_create", "delete")
    return partial(_set, manager, objs, clear=clear, through_defaults=through_defaults)


async def _set(manager: Any, objs: Iterable[Any], *, clear: bool, through_defaults: Any) -> None:
    # Force evaluation of `objs` in case it's a queryset whose value could be affected by `clear()`.
    objs = await evaluated(objs)
    using = dr.relation_alias(manager)
    async with async_atomic(using, savepoint=False):
        dr.forget_prefetched(manager)
        if clear:
            await _clear_base(manager, using)
            await _add_base(manager, objs, through_defaults, using)
            return
        old = await evaluate_list(dr.current_target_ids(manager, using))
        await load_keys(manager, objs, "aset")
        old_ids, new_objs = dr.split_targets(manager, old, objs)
        await _remove_items(manager, tuple(old_ids), using)
        await _add_base(manager, tuple(new_objs), through_defaults, using)


async def _add_base(manager: Any, objs: tuple[Any, ...], through_defaults: Any, using: str) -> None:
    source, target = manager.source_field_name, manager.target_field_name
    async with async_atomic(using, savepoint=False):
        await _add_items(manager, source, target, objs, through_defaults, using)
        # If this is a symmetrical m2m relation to self, add the mirror entry in the m2m table.
        if manager.symmetrical:
            await _add_items(manager, target, source, objs, through_defaults, using)


async def _add_items(
    manager: Any,
    source_field_name: str,
    target_field_name: str,
    objs: tuple[Any, ...],
    through_defaults: Any,
    using: str,
) -> None:
    if not objs:
        return
    defaults = dict(dc.resolve_callables(through_defaults or {}))
    await load_keys(manager, objs, "aadd")
    ids = dr.target_ids(manager, target_field_name, objs)
    can_ignore_conflicts, must_send_signals, can_fast_add = await run_scopeless_core(
        _add_plan_core(manager, using, source_field_name)
    )
    if can_fast_add:
        rows = dr.through_rows(manager, source_field_name, target_field_name, ids, {})
        await _insert(manager, rows, using, ignore_conflicts=True)
        return
    taken = dr.taken_ids(manager, source_field_name, target_field_name, using, ids)
    missing = dr.missing_ids(ids, await evaluate_list(taken))
    if must_send_signals:
        await _send(manager, "pre_add", missing, using)
    # Add the ones that aren't there already.
    rows = dr.through_rows(manager, source_field_name, target_field_name, missing, defaults)
    await _insert(manager, rows, using, ignore_conflicts=can_ignore_conflicts)
    if must_send_signals:
        await _send(manager, "post_add", missing, using)


def _add_plan_core(manager: Any, using: str, source: str) -> Core[tuple[bool, bool, bool]]:
    return (yield InScope(using, lambda _wrapper: dr.add_plan(manager, using, source)))


async def _insert(manager: Any, rows: list[Any], using: str, *, ignore_conflicts: bool) -> None:
    await writes.bulk_create(
        None,
        dr.through_queryset(manager, using),
        rows,
        batch_size=None,
        ignore_conflicts=ignore_conflicts,
        update_conflicts=False,
        update_fields=None,
        unique_fields=None,
    )


async def _remove_items(manager: Any, objs: tuple[Any, ...], using: str) -> None:
    if not objs:
        return
    await load_keys(manager, objs, "aremove")
    old_ids = dr.removed_ids(manager, objs)
    async with async_atomic(using, savepoint=False):
        await _send(manager, "pre_remove", old_ids, using)
        await delete_queryset(dr.removing(manager, old_ids, using))
        await _send(manager, "post_remove", old_ids, using)


async def _clear_base(manager: Any, using: str) -> None:
    async with async_atomic(using, savepoint=False):
        await _send(manager, "pre_clear", None, using)
        await delete_queryset(dr.clearing(manager, using))
        await _send(manager, "post_clear", None, using)


async def _send(manager: Any, action: str, pk_set: set[Any] | None, using: str) -> None:
    if dr.has_receivers(manager):
        await run_core(_send_core(manager, action, pk_set, using), using)


def _send_core(manager: Any, action: str, pk_set: set[Any] | None, using: str) -> Core[None]:
    named = {
        "action": action,
        "instance": manager.instance,
        "reverse": manager.reverse,
        "model": manager.model,
        "pk_set": pk_set,
        "using": using,
        "raw": False,
    }
    yield SendSignal(dr.m2m_changed, manager.through, named)


# -- an object and its row of the through table --------------------------------------------------------------
def acreate(manager: Any, queryset: Any, fetch_mode: Any, kwargs: dict[str, Any]) -> Write[Any]:
    through_defaults = kwargs.pop("through_defaults", None)
    _refuse_creating(manager, queryset, "create")
    return partial(_create, manager, queryset, fetch_mode, kwargs, through_defaults)


def _refuse_creating(manager: Any, queryset: Any, name: str) -> None:
    writes.check_create(manager, queryset, name)
    _refuse(manager, f"a{name}", "bulk_create")


async def _create(
    manager: Any, queryset: Any, fetch_mode: Any, kwargs: dict[str, Any], through_defaults: Any
) -> Any:
    new_obj = await writes.create(manager, queryset, fetch_mode, kwargs)
    await _add(manager, (new_obj,), through_defaults)
    return new_obj


def aget_or_create(
    manager: Any, queryset: Any, fetch_mode: Any, defaults: Any, kwargs: dict[str, Any]
) -> Write[tuple[Any, bool]]:
    through_defaults = kwargs.pop("through_defaults", None)
    _refuse_creating(manager, queryset, "get_or_create")
    find = partial(writes.get_or_create, manager, queryset, fetch_mode, defaults, kwargs)
    return partial(_find, manager, find, through_defaults)


def aupdate_or_create(
    manager: Any,
    queryset: Any,
    fetch_mode: Any,
    defaults: Any,
    create_defaults: Any,
    kwargs: dict[str, Any],
) -> Write[tuple[Any, bool]]:
    through_defaults = kwargs.pop("through_defaults", None)
    _refuse_creating(manager, queryset, "update_or_create")
    find = partial(
        writes.update_or_create, manager, queryset, fetch_mode, defaults, create_defaults, kwargs
    )
    return partial(_find, manager, find, through_defaults)


async def _find(
    manager: Any, find: Write[tuple[Any, bool]], through_defaults: Any
) -> tuple[Any, bool]:
    obj, created = await find()
    # We only need to add() if created because if we got an object back from get() then the relationship
    # already exists.
    if created:
        await _add(manager, (obj,), through_defaults)
    return obj, created

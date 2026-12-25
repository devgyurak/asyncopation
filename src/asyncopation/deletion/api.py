"""The entry functions of ``aq(qs).adelete()`` and ``adelete(obj)`` (ADR-0013 Decisions 1, 2 and 4).

``QuerySet.delete`` / ``Model.delete``: the preamble (Django's checks and what is collected), the
alias (the write router, outside any scope), the collect core on ``run_scopeless_core``, the delete
core on ``run_core``, then the pk reset of every deleted instance (and, for a QuerySet, of its
result cache).
"""

# Ported from django/db/models/query.py::QuerySet.delete @ 6.1.3
# Ported from django/db/models/base.py::Model.delete @ 6.1.3
# Changes: the collector is the collect core (driven by run_scopeless_core) and the delete core
# (driven by run_core); `can_defer_constraint_checks` is read once from the compile-only wrapper
# of the alias; the delete query drops its `prefetch_related` lookups (ADR-0013 Decision 1); the
# pk reset of `Collector.delete` runs here, after the delete core returned; a model that overrides
# `delete()` / `adelete()` is refused, as `aq(qs).adelete()` refuses such a QuerySet class.

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from asyncopation._django import deletion as dd
from asyncopation._django import update as dupdate
from asyncopation.connection import lifecycle
from asyncopation.deletion.collect import collect_core, collect_instance_core
from asyncopation.deletion.delete import delete_core
from asyncopation.deletion.plan import DeletionPlan
from asyncopation.engine.runner import Core, run_core, run_scopeless_core

__all__ = ["adelete", "delete_base", "delete_queryset", "refuse_own_delete"]

refuse_own_delete = dd.refuse_own_delete


def adelete(
    obj: Any, *, using: str | None = None, keep_parents: bool = False
) -> Coroutine[Any, Any, tuple[int, dict[str, int]]]:
    """Delete the model instance ``obj`` with Django's cascade rules, as ``obj.delete()``: the number
    of deleted rows and the count per model label. ``using`` is the database (the write router's by
    default); ``keep_parents=True`` keeps the parent rows of a multi-table inheritance child.
    ``pre_delete`` / ``post_delete`` are sent and the pks of the deleted instances become ``None``. Not to be
    confused with Django's ``obj.adelete()``, which deletes on Django's own connection and raises
    ``TransactionEscapeError`` inside an ``async_atomic`` block.

    Checked when called, before the coroutine exists, as ``aq(qs).adelete()``: a model that overrides
    ``delete()`` or ``adelete()`` raises ``NotImplementedError``, because its own method would be
    bypassed; an instance without a pk raises ``ValueError``."""
    dd.check_deletable(obj)
    return _delete_instance(obj, using, keep_parents)


def delete_base(
    obj: Any, using: str | None, keep_parents: bool
) -> Coroutine[Any, Any, tuple[int, dict[str, int]]]:
    """``AsyncModel.adelete()`` (ADR-0019): the base implementation for a model's own ``adelete()``."""
    dd.check_deletable_base(obj)
    return _delete_instance(obj, using, keep_parents)


async def _delete_instance(
    obj: Any, using: str | None, keep_parents: bool
) -> tuple[int, dict[str, int]]:
    alias = dd.write_alias(obj, using)
    return await _collect_and_delete(
        alias,
        lambda can_defer: collect_instance_core(
            obj, using=alias, can_defer_constraint_checks=can_defer, keep_parents=keep_parents
        ),
    )


async def delete_queryset(queryset: Any) -> tuple[int, dict[str, int]]:
    """``queryset.delete()``: the number of deleted rows and the count per model label."""
    del_query = dd.delete_query_of(queryset)
    using = del_query.db
    result = await _collect_and_delete(
        using,
        lambda can_defer: collect_core(
            del_query, using=using, origin=queryset, can_defer_constraint_checks=can_defer
        ),
    )
    # Clear the result cache, in case this QuerySet gets reused.
    dupdate.clear_result_cache(queryset)
    return result


async def _collect_and_delete(
    using: str, collect: Callable[[bool], Core[DeletionPlan]]
) -> tuple[int, dict[str, int]]:
    """``collector.collect(...)``, ``collector.delete()`` and its pk reset."""
    await lifecycle.ensure_driver(using)
    can_defer = dd.can_defer_constraint_checks(lifecycle.compile_wrapper(using))
    plan = await run_scopeless_core(collect(can_defer))
    result = await run_core(delete_core(plan), using)
    dd.reset_pks((deletion.model, deletion.instances) for deletion in plan.data)
    return result

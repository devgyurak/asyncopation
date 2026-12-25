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
# pk reset of `Collector.delete` runs here, after the delete core returned; the async version a model
# or a QuerySet class declares of its own `delete()` is called, and an override without one is refused (ADR-0023).

from __future__ import annotations

import sys
from collections.abc import Callable, Coroutine
from typing import Any

from asyncopation._django import deletion as dd
from asyncopation._django import update as dupdate
from asyncopation._django.create import Version, version_layer, version_target
from asyncopation._django.overrides import next_twin
from asyncopation._django.save import given_options
from asyncopation._django.versions import Caller, goes_on
from asyncopation.connection import lifecycle
from asyncopation.deletion.collect import collect_core, collect_instance_core
from asyncopation.deletion.delete import delete_core
from asyncopation.deletion.plan import DeletionPlan
from asyncopation.engine.runner import Core, run_core, run_scopeless_core

__all__ = ["adelete", "adelete_base", "adelete_port", "delete_queryset", "own_adelete"]

own_adelete = dd.own_adelete


def adelete(
    obj: Any, *, using: str | None = None, keep_parents: bool = False
) -> Coroutine[Any, Any, tuple[int, dict[str, int]]]:
    """Delete the model instance ``obj`` with Django's cascade rules, as ``obj.delete()``: the number
    of deleted rows and the count per model label. ``using`` is the database (the write router's by
    default); ``keep_parents=True`` keeps the parent rows of a multi-table inheritance child.
    ``pre_delete`` / ``post_delete`` are sent and the pks of the deleted instances become ``None``. Not to be
    confused with Django's ``obj.adelete()``, which deletes on Django's own connection and raises
    ``TransactionEscapeError`` inside an ``async_atomic`` block.

    A model that overrides ``delete()`` needs its async version, an ``adelete()`` marked with
    :func:`asyncopation.async_override`, which this function then calls with the arguments that were given;
    without one it raises ``NotImplementedError`` when called, before the coroutine exists. An instance without a
    pk raises ``ValueError``."""
    dd.check_instance(obj)
    if dd.own_adelete(type(obj)):
        return obj.adelete(**given_options({"using": using, "keep_parents": keep_parents}))
    dd.check_deletable_base(obj)
    return _delete_instance(obj, using, keep_parents)


def adelete_base(
    obj: Any,
    *,
    using: str | None = None,
    keep_parents: bool = False,
    behind: type | None = None,
) -> Coroutine[Any, Any, tuple[int, dict[str, int]]]:
    """The base implementation of :func:`adelete`, for a model's own ``adelete()`` to call where its
    ``delete()`` calls ``super().delete()``: the ``adelete()`` of the next class behind the one the call is written
    in, or else Asyncopation's. ``behind`` names that class for a call from outside of the model's classes. Everyone else calls ``adelete(obj)``, which runs the override. It raises
    ``NotImplementedError`` when another class of the model overrides ``delete()`` and has no async version,
    because that one would be skipped."""
    dd.check_instance(obj)
    dd.check_deletable_base(obj)
    parent = next_twin(type(obj), "delete", Caller(sys._getframe(1).f_code, behind))
    if parent is not None:
        given = {"using": using, "keep_parents": keep_parents}
        return goes_on(parent, obj).adelete(**given_options(given))
    return _delete_instance(obj, using, keep_parents)


def adelete_port(
    obj: Any, *, using: str | None, keep_parents: bool
) -> Coroutine[Any, Any, tuple[int, dict[str, int]]]:
    """The port of ``Model.delete``, behind every ``adelete()`` of the model: ``AsyncModel.adelete()`` ends
    here."""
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


def delete_queryset(
    queryset: Any, base: Any = None, deleted: Callable[[], None] = lambda: None
) -> Coroutine[Any, Any, tuple[int, dict[str, int]]]:
    """``queryset.delete()``: the number of deleted rows and the count per model label; ``deleted`` is called
    after it. The declared ``adelete()`` of its class runs instead (ADR-0023), unless it is the ``base`` that
    ``aq_base()`` was given."""
    version = version_layer(None, queryset, "delete", base=base)
    if version is not None:
        return _delete_with_version(queryset, version, deleted)
    return _delete_rows(queryset, deleted)


async def _delete_with_version(queryset: Any, version: Version, deleted: Callable[[], None]) -> Any:
    result = await version_target(None, queryset, version, None).adelete()
    dupdate.clear_result_cache(queryset)  # the version may have worked on a clone
    deleted()
    return result


async def _delete_rows(queryset: Any, deleted: Callable[[], None]) -> tuple[int, dict[str, int]]:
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
    deleted()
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

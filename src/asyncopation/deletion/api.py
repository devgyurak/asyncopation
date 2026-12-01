"""The entry function of ``aq(qs).adelete()`` (ADR-0013 Decisions 1, 2 and 4).

``QuerySet.delete``: the preamble (Django's checks and the delete query), the alias (the write
router, outside any scope), the collect core on ``run_scopeless_core``, the delete core on
``run_core``, then the pk reset of every deleted instance and the reset of the QuerySet's result
cache.
"""

# Ported from django/db/models/query.py::QuerySet.delete @ 6.1.3
# Changes: the collector is the collect core (driven by run_scopeless_core) and the delete core
# (driven by run_core); `can_defer_constraint_checks` is read once from the compile-only wrapper
# of the alias; the delete query drops its `prefetch_related` lookups (ADR-0013 Decision 1); the
# pk reset of `Collector.delete` runs here, after the delete core returned.

from __future__ import annotations

from typing import Any

from asyncopation._django import deletion as dd
from asyncopation._django import update as dupdate
from asyncopation.connection import lifecycle
from asyncopation.deletion.collect import collect_core
from asyncopation.deletion.delete import delete_core
from asyncopation.engine.runner import run_core, run_scopeless_core

__all__ = ["delete_queryset"]


async def delete_queryset(queryset: Any) -> tuple[int, dict[str, int]]:
    """``queryset.delete()``: the number of deleted rows and the count per model label."""
    del_query = dd.delete_query_of(queryset)
    using = del_query.db
    await lifecycle.ensure_driver(using)
    can_defer = dd.can_defer_constraint_checks(lifecycle.compile_wrapper(using))
    plan = await run_scopeless_core(
        collect_core(del_query, using=using, origin=queryset, can_defer_constraint_checks=can_defer)
    )
    num_deleted, num_deleted_per_model = await run_core(delete_core(plan), using)
    dd.reset_pks((deletion.model, deletion.instances) for deletion in plan.data)

    # Clear the result cache, in case this QuerySet gets reused.
    dupdate.clear_result_cache(queryset)
    return num_deleted, num_deleted_per_model

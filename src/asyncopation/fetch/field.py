"""The deferred-field fetcher's cores (ADR-0010 Decisions 4, 5 and 8).

``fetch_one_core`` is ``DeferredAttribute.fetch_one`` (the ``refresh_from_db(fields=[attname])``
subset: one ``get()``) and ``fetch_many_core`` is ``DeferredAttribute.fetch_many`` (the flat
``values_list().in_bulk()``: one ``BatchSize``, then one ``Evaluate`` per batch, sequentially). Both
are driven by ``engine.runner.run_scopeless_core``; their pure halves live in
``asyncopation._django.deferred``.
"""

# Ported from django/db/models/query_utils.py::DeferredAttribute.fetch_one, DeferredAttribute.fetch_many @ 6.1.3
# Changes: `fetch_one` runs the `refresh_from_db` subset of `_django.deferred` around `get_core`
# (one `Evaluate`); its no-row outcome (Django's `DoesNotExist`) and its write-back re-check the
# attname and the pk (ADR-0010 Decision 8: the error is raised, and the values written, only when
# neither changed during the await); it returns the write-back's `WriteBack` (the relation fields
# its loop processed), or False when it skipped it. `fetch_many` asks the runner for
# `bulk_batch_size` (`BatchSize`) and evaluates each batch with one `Evaluate`.
# Ported from django/db/models/base.py::Model.refresh_from_db @ 6.1.3
# Changes: the `fields=[attname]` subset in `_django.deferred`; here only `db_instance_qs.get()`, as
# `get_core`.
# Ported from django/db/models/query.py::QuerySet.in_bulk @ 6.1.3
# Changes: the flat branch in `_django.deferred`; here `connections[self.db].ops.bulk_batch_size()`
# as a `BatchSize` request and `tuple(qs.filter(...))` per batch as an `Evaluate` request.

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from asyncopation._django import deferred, fetch
from asyncopation._django import query as dq
from asyncopation.engine.cores import get_core
from asyncopation.engine.runner import BatchSize, Core, Evaluate
from asyncopation.fetch.forward import NoRow

__all__ = ["fetch_many_core", "fetch_one_core"]


def fetch_one_core(
    fetcher: fetch.Fetcher, instance: Any
) -> Core[deferred.WriteBack | Literal[False]]:
    """``fetch_one``: reload the field of ``instance`` with one ``get()`` and write it back; the
    write-back's :class:`~asyncopation._django.deferred.WriteBack`, or False when it was skipped
    (another task wrote the field or changed the pk during the await). The prefetched-objects early
    return of ``refresh_from_db`` counts as done, with nothing processed: it runs no query and
    ``__get__`` then raises ``DoesNotExist``, as in Django."""
    key = fetcher.key(instance)
    db_instance_qs = deferred.refresh_queryset(fetcher, instance)
    if db_instance_qs is None:
        return deferred.WriteBack(frozenset())
    db_instance = yield from get_core(db_instance_qs, (), {}, missing=NoRow(db_instance_qs.model))
    if isinstance(db_instance, NoRow):
        if deferred.skips_write_back(fetcher, instance, key):
            # Decision 8: no row for a pk the instance no longer has, or the field was written
            # meanwhile; `afetch` reads it through `__get__` or loads the new pk.
            return False
        # Django's `get()` raises here: its QuerySet model's `DoesNotExist`, with its message.
        raise dq.does_not_exist(db_instance.model)
    written = deferred.write_back(fetcher, instance, db_instance, key)
    return False if written is None else written


def fetch_many_core(fetcher: fetch.Fetcher, instances: Sequence[Any]) -> Core[None]:
    """``fetch_many`` over the live peers: one ``in_bulk`` query (one per batch) for every peer whose
    field is missing."""
    bulk = deferred.prepare_many(fetcher, instances)
    if bulk is None:
        return
    batch_size = yield BatchSize(bulk.alias, bulk.batch_fields, len(bulk.id_list))
    rows: list[Any] = []
    for queryset in deferred.bulk_batches(bulk, batch_size):
        rows += yield Evaluate(queryset)
    deferred.assign_many(fetcher, bulk, deferred.in_bulk_result(bulk, rows))

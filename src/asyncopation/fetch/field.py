"""The deferred-field fetcher's cores (ADR-0010 Decisions 4, 5 and 8).

``fetch_one_core`` is ``DeferredAttribute.fetch_one`` (the ``refresh_from_db(fields=[attname])``
subset: one ``get()``) and ``fetch_many_core`` is ``DeferredAttribute.fetch_many`` (the flat
``values_list().in_bulk()``), which lives in ``engine.deferred`` because a prefetch loads deferred
keys with it too. Both are driven by ``engine.runner.run_scopeless_core``; their pure halves live in
``asyncopation._django.deferred``.
"""

# Ported from django/db/models/query_utils.py::DeferredAttribute.fetch_one @ 6.1.3
# Changes: `fetch_one` runs the `refresh_from_db` subset of `_django.deferred` around `get_core`
# (one `Evaluate`, or an `Await` of the declared `aget()`); its no-row outcome (Django's `DoesNotExist`) and its write-back re-check the
# attname and the pk (ADR-0010 Decision 8: the error is raised, and the values written, only when
# neither changed during the await); it returns the write-back's `WriteBack` (the relation fields
# its loop processed), or False when it skipped it.
# Ported from django/db/models/base.py::Model.refresh_from_db @ 6.1.3
# Changes: the `fields=[attname]` subset in `_django.deferred`; here only `db_instance_qs.get()`, as
# `get_core`.

from __future__ import annotations

from typing import Any, Literal

from asyncopation._django import deferred, fetch
from asyncopation.engine.cores import NoRow, get_core, raise_no_row
from asyncopation.engine.deferred import fetch_many_core
from asyncopation.engine.runner import Core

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
        try:
            raise_no_row(db_instance)
        finally:
            del db_instance  # it may hold the error, whose traceback holds this frame
    written = deferred.write_back(fetcher, instance, db_instance, key)
    return False if written is None else written

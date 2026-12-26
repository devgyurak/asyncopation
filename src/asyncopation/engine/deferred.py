"""Loading deferred fields of several instances (ADR-0010 Decisions 4, 6 and 8).

``fetch_many_core`` is ``DeferredAttribute.fetch_many`` (the flat ``values_list().in_bulk()``: one
``BatchSize``, then one ``Evaluate`` per batch, sequentially), which ``afetch()`` runs for the peers
of an instance. ``load_keys_core`` runs it for the key attnames a prefetch or a deletion's collect
phase is about to read, where
Django would load each one synchronously through its instance's fetch mode. Both are driven by
``engine.runner.run_scopeless_core``; the pure halves live in ``asyncopation._django.deferred``.
"""

# Ported from django/db/models/query_utils.py::DeferredAttribute.fetch_many @ 6.1.3
# Changes: `in_bulk()` is `engine.cores.in_bulk_core`; the assignment re-checks the attname and the pk
# (ADR-0010 Decision 8).

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from typing import Any

from asyncopation._django import deferred, fetch
from asyncopation.engine.cores import in_bulk_core
from asyncopation.engine.runner import Await, Core

__all__ = ["fetch_many_core", "load_keys_core"]


def fetch_many_core(
    fetcher: fetch.Fetcher, instances: Sequence[Any], *, for_get: bool = False
) -> Core[None]:
    """``fetch_many`` over the live peers: one ``in_bulk`` query (one per batch) for every peer whose
    field is missing. ``for_get``: where Django runs ``fetch_one`` for each instance."""
    bulk = deferred.prepare_many(fetcher, instances, for_get=for_get)
    if bulk is None:
        return
    if bulk.in_bulk is None:
        value_by_pk = yield Await(lambda: bulk.queryset.ain_bulk(bulk.pks))
    else:
        value_by_pk = yield from in_bulk_core(bulk.in_bulk)
    deferred.assign_many(fetcher, bulk, value_by_pk)


def load_keys_core(
    instances: Collection[Any], deferred_of: Callable[[Any], str | None], name: str
) -> Core[None]:
    """Load every attname ``deferred_of`` names on ``instances`` (None: nothing deferred there), one
    query per field and alias, until it names none. A vanished row raises the ``DoesNotExist`` Django
    raises for the first instance it reads; ``name`` is the lookup a refusal names."""
    while True:
        pending = [(obj, attname) for obj in instances if (attname := deferred_of(obj)) is not None]
        if not pending:
            return
        first, attname = pending[0]
        fetcher = _fetcher(first, attname, name)
        value = deferred.field_before_fetch(fetcher, first)
        while isinstance(
            value, fetch.LoadAttname
        ):  # the parent chain reads another deferred attname
            fetcher = _fetcher(first, value.attname, name)
            value = deferred.field_before_fetch(fetcher, first)
        if value is not fetch.FETCH:
            continue  # answered by the parent chain
        model, alias = fetcher.descriptor.field.model, first._state.db
        same = [obj for obj, _ in pending if isinstance(obj, model) and obj._state.db == alias]
        key = fetcher.key(first)
        yield from fetch_many_core(fetcher, same, for_get=True)
        if fetcher.key(first) == key:  # else its new row is loaded in the next round
            deferred.field_after_fetch(fetcher, first)  # DoesNotExist when its row is gone


def _fetcher(instance: Any, attname: str, name: str) -> fetch.Fetcher:
    if not hasattr(type(instance), attname):
        # An object of another model (the targets of a generic foreign key may be mixed): Django's
        # read of the key fails the same way.
        raise AttributeError(
            f"'{type(instance).__name__}' object has no attribute '{attname}'",
            name=attname,
            obj=instance,
        )
    fetch.refuse_nested_target(fetch.LoadAttname(instance, attname), name)
    return fetch.resolve(instance, attname)

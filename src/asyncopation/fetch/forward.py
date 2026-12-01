"""The forward many-to-one / one-to-one fetcher's cores (ADR-0010 Decisions 5 and 8).

``fetch_one_core`` is ``ForwardManyToOneDescriptor.fetch_one`` (with ``get_object``, the
``ForwardOneToOneDescriptor`` parent-link branch included) and ``fetch_many_core`` is ``fetch_many``
(the single-level prefetch core). Both yield only ``Evaluate`` and are driven by
``engine.runner.run_scopeless_core``; their pure halves live in ``asyncopation._django.fetch``.
"""

# Ported from django/db/models/fields/related_descriptors.py::ForwardManyToOneDescriptor.fetch_one, ForwardManyToOneDescriptor.fetch_many, ForwardManyToOneDescriptor.get_object, ForwardOneToOneDescriptor.get_object @ 6.1.3
# Changes: `qs.get()` is `get_core` (one `Evaluate`); the assignment after it, and its no-row
# outcome (Django's `DoesNotExist`), re-check the relation (against the entry cached when the core
# started) and the key (ADR-0010 Decision 8: the error is raised only when neither changed during
# the await); `fetch_one` returns whether it assigned. `fetch_many` gets the missing instances from its caller
# (`_django.fetch.missing_instances`, its first line) and passes `FETCH_RAISE_PEERS` to the prefetch
# core (Decision 3).
# Ported from django/db/models/query.py::QuerySet.get @ 6.1.3
# Changes: only its no-row error, raised by the forward `fetch_one` core after the Decision 8
# re-check (`get_core` returns a sentinel for no row): the QuerySet model's `DoesNotExist` with
# Django's message (`_django.query.does_not_exist`).

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from asyncopation._django import fetch
from asyncopation._django import query as dq
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation.engine.cores import get_core
from asyncopation.engine.prefetch_level import prefetch_level_core
from asyncopation.engine.runner import Core

__all__ = ["NoRow", "fetch_many_core", "fetch_one_core"]


@dataclass(frozen=True, slots=True)
class NoRow:
    """``get()`` found no row; ``model`` is its QuerySet's (Django's ``DoesNotExist`` is that
    model's, which a ``get_queryset`` override may make a proxy)."""

    model: Any


def get_object(fetcher: fetch.Fetcher, instance: Any, *, report_no_row: bool = False) -> Core[Any]:
    """``get_object``: the MTI parent built from the child's columns, else one ``get()`` (which
    returns a :class:`NoRow` for no row when ``report_no_row``)."""
    rel_obj = fetch.parent_from_columns(fetcher, instance)  # ForwardOneToOneDescriptor's branch
    if rel_obj is not None:
        return rel_obj
    descriptor = fetcher.descriptor
    qs = descriptor.get_queryset(instance=instance)
    # Assuming the database enforces foreign keys, this won't fail.
    filter_ = descriptor.field.get_reverse_related_filter(instance)
    missing = NoRow(qs.model) if report_no_row else None
    return (yield from get_core(qs, (filter_,), {}, missing=missing))


def fetch_one_core(fetcher: fetch.Fetcher, instance: Any) -> Core[bool]:
    """``fetch_one``: load the related object of ``instance`` and cache it; whether it did (not
    when another task changed the key or cached the relation during the await)."""
    key = fetcher.key(instance)
    baseline = fetch.cached_entry(fetcher, instance)  # the copy of a key write-back, or UNCACHED
    rel_obj = yield from get_object(fetcher, instance, report_no_row=True)
    if isinstance(rel_obj, NoRow):
        if fetch.skips_assignment(fetcher, instance, key, baseline):
            # Decision 8: no row for a key the instance no longer has, or the relation was cached
            # meanwhile; `afetch` reads it through `__get__`'s pre-checks or loads the new key.
            return False
        # Django's `get()` raises here: its QuerySet model's `DoesNotExist`, with its message.
        raise dq.does_not_exist(rel_obj.model)
    return fetch.forward_fetch_one_assign(fetcher, instance, key, rel_obj, baseline)


def fetch_many_core(fetcher: fetch.Fetcher, missing_instances: Sequence[Any]) -> Core[None]:
    """``fetch_many`` for the peers whose relation is missing: one query for all of them."""
    yield from prefetch_level_core(
        missing_instances, fetcher.descriptor.field.name, mode=FETCH_RAISE_PEERS
    )

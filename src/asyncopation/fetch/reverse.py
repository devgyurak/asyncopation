"""The reverse one-to-one fetcher's cores (ADR-0010 Decisions 5 and 8).

``fetch_one_core`` is ``ReverseOneToOneDescriptor.fetch_one`` and ``fetch_many_core`` its
``fetch_many`` (the prefetch core). Both yield only ``Evaluate`` (and an ``Await`` for the project's own ``aget()``) and are driven by
``engine.runner.run_scopeless_core``; their pure halves live in ``asyncopation._django.fetch``.
"""

# Ported from django/db/models/fields/related_descriptors.py::ReverseOneToOneDescriptor.fetch_one, ReverseOneToOneDescriptor.fetch_many @ 6.1.3
# Changes: `get()` is `get_core` (one `Evaluate`, or an `Await` of the declared `aget()`); the assignment after it re-checks the relation
# and the key (ADR-0010 Decision 8); `fetch_one` returns whether it assigned. `fetch_many` gets the
# missing instances from its caller (`_django.fetch.missing_instances`, its first line) and passes
# `FETCH_RAISE_PEERS` to the prefetch core (Decision 3).

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from asyncopation._django import fetch
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation.engine.cores import get_core
from asyncopation.engine.prefetch import prefetch_core
from asyncopation.engine.runner import Core

__all__ = ["fetch_many_core", "fetch_one_core"]


def fetch_one_core(fetcher: fetch.Fetcher, instance: Any) -> Core[bool]:
    """``fetch_one``: load the related object of ``instance`` (None when there is none) and cache
    it; whether it did (not when another task changed the key or cached the relation during the
    await)."""
    descriptor = fetcher.descriptor
    key = fetcher.key(instance)
    # Kept for backwards compatibility with overridden get_forward_related_filter()
    filter_args = descriptor.related.field.get_forward_related_filter(instance)
    try:
        rel_obj = yield from get_core(descriptor.get_queryset(instance=instance), (), filter_args)
    except descriptor.related.related_model.DoesNotExist:
        rel_obj = None
    return fetch.reverse_fetch_one_assign(fetcher, instance, key, rel_obj)


def fetch_many_core(fetcher: fetch.Fetcher, missing_instances: Sequence[Any]) -> Core[None]:
    """``fetch_many`` for the peers whose relation is missing: one query for all of them."""
    yield from prefetch_core(
        missing_instances,
        fetcher.descriptor.related.get_accessor_name(),
        mode=FETCH_RAISE_PEERS,
        refuse_select_for_update=True,
    )

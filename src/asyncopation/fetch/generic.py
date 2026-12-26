"""The generic foreign key fetcher's cores (ADR-0010 Decisions 5, 7 and 8).

``fetch_one_core`` is ``GenericForeignKeyDescriptor.fetch_one`` (the content type on a cold cache,
then the target) and ``fetch_many_core`` its ``fetch_many`` (the prefetch core: one
query per content type). Both yield only ``Evaluate`` (and an ``Await`` for the project's own ``aget()``) and are driven by
``engine.runner.run_scopeless_core``; their pure halves live in ``asyncopation._django.generic``.
"""

# Ported from django/contrib/contenttypes/fields.py::GenericForeignKeyDescriptor.fetch_one, GenericForeignKeyDescriptor.fetch_many @ 6.1.3
# Changes: `get_content_type` is `content_type_core` (one `Evaluate` on a cache miss) and
# `ct.get_object_for_this_type` is `get_core` (one `Evaluate`, or an `Await` of the declared `aget()`); the target's own ContentType is
# cached on its alias before the assignment (Decision 7); the assignment re-checks the key and the
# cache entry (Decision 8), and `fetch_one` returns whether it assigned. `fetch_many` gets the
# missing instances from its caller and passes `FETCH_RAISE_PEERS` to the prefetch core (Decision 3).

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from django.core.exceptions import ObjectDoesNotExist

from asyncopation._django import contenttypes, fetch, generic
from asyncopation._django import query as dq
from asyncopation._django.fetch_modes import FETCH_RAISE_PEERS
from asyncopation.engine.content_types import cache_target_types, content_type_core
from asyncopation.engine.cores import get_core
from asyncopation.engine.prefetch import prefetch_core
from asyncopation.engine.runner import Core

__all__ = ["fetch_many_core", "fetch_one_core"]


def fetch_one_core(fetcher: fetch.Fetcher, instance: Any) -> Core[bool]:
    """``fetch_one``: load the target of ``instance`` (None when it has none) and cache it; whether it
    did (not when another task changed the key or the cached object during the await)."""
    key = fetcher.key(instance)
    entry = generic.cached_entry(fetcher, instance)
    using = instance._state.db
    ct_id, pk_val = generic.fetch_one_key(key)
    rel_obj = None
    if ct_id is not None:
        ct = yield from content_type_core(contenttypes.by_id(using, ct_id))
        try:
            rel_obj = yield from get_core(generic.one_queryset(ct, using), (), {"pk": pk_val})
        except ObjectDoesNotExist:
            pass
        else:
            dq.set_peers(rel_obj, [])  # as Django's: the instance's mode, no peers
            yield from cache_target_types([rel_obj], fetcher.descriptor.field.for_concrete_model)
    return generic.fetch_one_assign(fetcher, instance, key, entry, rel_obj)


def fetch_many_core(fetcher: fetch.Fetcher, missing_instances: Sequence[Any]) -> Core[None]:
    """``fetch_many`` for the peers whose relation is missing: one query per content type."""
    yield from prefetch_core(
        missing_instances,
        fetcher.descriptor.field.name,
        mode=FETCH_RAISE_PEERS,
        refuse_select_for_update=True,
    )

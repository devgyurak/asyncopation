"""The ContentType loads of the generic foreign key fetchers (ADR-0010 Decision 7).

Django's ``GenericForeignKey.get_content_type`` runs a synchronous query on a cold ContentType cache.
These cores run that query as an ``Evaluate`` where Django would, then cache the row, so the pure
halves of ``_django.contenttypes`` find it. The rows are loaded in Django's default ``FETCH_ONE``
(Decision 3's exception): they go into a process-global cache that sync Django code reads.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django.db.models import FETCH_ONE  # ty: ignore[missing-module-member] - missing from django-types

from asyncopation._django import contenttypes
from asyncopation._django.contenttypes import LoadContentType
from asyncopation.engine.cores import NoRow, get_core
from asyncopation.engine.runner import Core

__all__ = ["cache_target_types", "content_type_core"]


def content_type_core(found: Any) -> Core[Any]:
    """The ContentType ``found`` stands for: itself when ``by_id`` / ``for_model`` answered from the
    cache, else the row of its query, now cached. No row raises ``ContentType.DoesNotExist``."""
    if not isinstance(found, LoadContentType):
        return found
    ct = yield from _load(found)
    if isinstance(ct, NoRow):
        raise contenttypes.missing_row(found)
    return contenttypes.store(found, ct)


def cache_target_types(targets: Iterable[Any], for_concrete_model: bool) -> Core[None]:
    """Cache the ContentType of every loaded target's model on the target's alias, so the next plain
    read of the generic foreign key, whose match check looks it up there, runs no query. A missing row
    is left to that read (Django would create it there)."""
    for model, alias in dict.fromkeys((type(obj), obj._state.db) for obj in targets):
        found = contenttypes.for_model(alias, model, for_concrete_model)
        if isinstance(found, LoadContentType):
            ct = yield from _load(found)
            if not isinstance(ct, NoRow):
                contenttypes.store(found, ct)


def _load(load: LoadContentType) -> Core[Any]:
    queryset = load.content_types.get_queryset()
    missing = NoRow(queryset.model)
    return (yield from get_core(queryset, (), load.lookup, missing=missing, mode=FETCH_ONE))

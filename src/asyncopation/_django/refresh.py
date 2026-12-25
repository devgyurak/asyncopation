"""``Model.refresh_from_db`` split at its query (ADR-0019; the ``fields=[attname]`` call of a deferred field:
ADR-0010 Decision 4). No awaits and no I/O."""

# Ported from django/db/models/base.py::Model.refresh_from_db @ 6.1.3
# Changes: split around `db_instance_qs.get()`: `refresh_queryset` is the part before it (None for the
# early return, when every field was a prefetched relation), `write_back` the part after it, which also
# returns the names of the relation fields its loop processed.

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django.db.models.constants import LOOKUP_SEP

__all__ = ["refresh_queryset", "write_back"]


def refresh_queryset(
    instance: Any,
    using: str | None = None,
    fields: Iterable[str] | None = None,
    from_queryset: Any = None,
) -> tuple[Any, set[str] | None]:
    """The QuerySet whose ``get()`` reloads ``instance`` (None: nothing to query), and the fields that are
    left to reload (None: every one that is not deferred)."""
    if fields is None:
        instance._prefetched_objects_cache = {}
    else:
        prefetched_objects_cache: Any = getattr(instance, "_prefetched_objects_cache", ())
        fields = set(fields)
        for field in fields.copy():
            if field in prefetched_objects_cache:
                del prefetched_objects_cache[field]
                fields.remove(field)
        if not fields:
            return None, fields
        if any(LOOKUP_SEP in f for f in fields):
            raise ValueError(
                f'Found "{LOOKUP_SEP}" in fields argument. Relations and transforms are not allowed in'
                " fields."
            )

    if from_queryset is None:
        hints = {"instance": instance}
        from_queryset = instance.__class__._base_manager.db_manager(using, hints=hints)
    elif using is not None:
        from_queryset = from_queryset.using(using)

    db_instance_qs = from_queryset.filter(pk=instance.pk)

    # Use provided fields, if not set then reload all non-deferred fields.
    deferred_fields = instance.get_deferred_fields()
    if fields is not None:
        db_instance_qs = db_instance_qs.only(*fields)
    elif deferred_fields:
        db_instance_qs = db_instance_qs.only(
            *{f.attname for f in instance._meta.concrete_fields if f.attname not in deferred_fields}
        )
    return db_instance_qs, fields


def write_back(instance: Any, db_instance: Any, fields: set[str] | None) -> frozenset[str]:
    """Copy the loaded fields and relation caches from ``db_instance`` onto ``instance`` and clear the stale
    ones; the names of the relation fields the loop processed."""
    relations: set[str] = set()
    non_loaded_fields = db_instance.get_deferred_fields()
    for field in instance._meta.fields:
        if field.attname in non_loaded_fields:
            # This field wasn't refreshed - skip ahead.
            continue
        if field.concrete:
            setattr(instance, field.attname, getattr(db_instance, field.attname))
        # Clear or copy cached foreign keys.
        if field.is_relation:
            relations.add(field.name)
            if field.is_cached(db_instance):
                field.set_cached_value(instance, field.get_cached_value(db_instance))
            elif field.is_cached(instance):
                field.delete_cached_value(instance)

    # Clear cached relations.
    for rel in instance._meta.related_objects:
        if (fields is None or rel.name in fields) and rel.is_cached(instance):
            rel.delete_cached_value(instance)

    # Clear cached private relations.
    for field in instance._meta.private_fields:
        if (
            (fields is None or field.name in fields)
            and field.is_relation
            and field.is_cached(instance)
        ):
            field.delete_cached_value(instance)

    instance._state.db = db_instance._state.db
    return frozenset(relations)

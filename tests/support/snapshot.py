"""Comparable, hashable snapshots of ORM results.

Types are part of every snapshot on purpose: async drivers may return a different Python type
for the same column (Decimal vs float, memoryview vs bytes, naive vs aware datetime, decoded vs
raw JSON). Equal values with different types are a mismatch.

Top-level values (a field, an annotation, a `values()` entry, a `values_list()` item) that compare
equal but read differently are recorded in a canonical form, so they differ too: a Decimal keeps its exponent (`Decimal("2.00")` vs `Decimal("2")`), a float its sign and
bits (`-0.0` vs `0.0`; `nan` equals itself), a datetime or time its tzinfo (`datetime.UTC` vs
`ZoneInfo("UTC")`), and a `values()` dict its key order. The contents of a dict or list value
(JSON, hstore, arrays) are compared as `json.dumps(..., default=str)` text.
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from typing import Any, cast

from django.db.models import Model

type Snapshot = tuple[Any, ...]

# Type-name slot of a field that ``only()``/``defer()`` left unloaded. ``<`` cannot occur in a
# class name, so it never collides with a real type name.
DEFERRED_TYPE = "<deferred>"
# Marks the rows of a multi-valued prefetch among the related objects.
PREFETCHED = "<prefetched>"


def snapshot_value(value: Any, _path: frozenset[int] = frozenset()) -> tuple[str, Any]:
    type_name = type(value).__name__
    if isinstance(value, Model):
        return type_name, _snapshot(value, _path)
    if isinstance(value, memoryview):
        return type_name, value.tobytes()
    if isinstance(value, Decimal):
        return type_name, str(value)
    if isinstance(value, float):
        return type_name, value.hex()
    if isinstance(value, dt.datetime | dt.time):
        return type_name, (value.isoformat(), type(value.tzinfo).__name__, str(value.tzinfo))
    if isinstance(value, list) and value and all(isinstance(v, Model) for v in value):
        return type_name, tuple(_snapshot(v, _path) for v in value)  # e.g. Prefetch(to_attr=...)
    if isinstance(value, dict | list):
        return type_name, json.dumps(value, sort_keys=True, default=str)
    if isinstance(value, tuple):
        items = tuple(snapshot_value(v, _path) for v in value)
        fields = getattr(value, "_fields", None)  # a namedtuple: its field names are part of it
        return type_name, items if fields is None else (fields, items)
    return type_name, value


def snapshot(obj: Model) -> Snapshot:
    """Model label, fields, annotations and ``select_related`` objects of one instance.

    Shape: ``(label, fields, annotations, related)`` where ``fields`` and ``annotations`` are
    ``((name, type name, value)...)`` and ``related`` is ``((cache_name, snapshot | None)...)``.

    A field deferred by ``only()``/``defer()`` is never read (reading would run a hidden query on
    the sync side - FETCH_PEERS also fills peer instances - and raise
    ``SynchronousOnlyOperation`` (core async) or ``FieldFetchBlocked`` (FETCH_RAISE_PEERS, ADR-0010) on
    the async side): it is recorded as ``(attname, "<deferred>", None)``, so "deferred" differs
    from any loaded value. The rule applies to related objects too.

    Annotations (``qs.annotate(...)``) are stored as plain instance attributes: they are the public
    attributes that are not concrete fields (``extra(select=...)`` values and
    ``Prefetch(to_attr=...)`` lists count too). Other private state is ignored, so annotation
    aliases starting with ``_`` are not compared - do not generate them.

    Related objects cached in ``_state.fields_cache`` (``select_related``) are snapshotted
    recursively and sorted by cache name. A relation that was not loaded has no entry; one loaded
    as ``None`` (nullable FK, missing reverse one-to-one) is ``(name, None)``. An object already on
    the recursion path (a one-to-one cycle) becomes ``("<ref>", label, pk snapshot)``.
    The whole ``_state.fields_cache`` is compared, so besides ``select_related`` it covers
    single-valued ``prefetch_related`` results (forward FK, one-to-one, GenericForeignKey) and the
    known related objects of related managers. It reflects the state at call time: do not touch
    relations lazily before snapshotting. ``_prefetched_objects_cache`` (multi-valued prefetch:
    reverse FK, M2M, GenericRelation) follows as ``(cache_name, ("<prefetched>", snapshots))``, the
    rows of each cached QuerySet in order (``None``: one that is not evaluated). Object identity is
    encoded only through these back-references, not for repeated (acyclic) occurrences.
    """
    return _snapshot(obj, frozenset())


def _snapshot(obj: Model, path: frozenset[int]) -> Snapshot:
    if id(obj) in path:
        return ("<ref>", obj._meta.label, snapshot_value(obj.pk))
    path = path | {id(obj)}
    fields = obj._meta.concrete_fields
    attnames = {f.attname for f in fields}
    annotations = sorted(
        (name, value)
        for name, value in vars(obj).items()
        if not name.startswith("_") and name not in attnames
    )
    deferred = obj.get_deferred_fields()  # reads __dict__ only: no I/O
    return (
        obj._meta.label,
        tuple(
            (f.attname, DEFERRED_TYPE, None)
            if f.attname in deferred
            else (f.attname, *snapshot_value(getattr(obj, f.attname)))
            for f in fields
        ),
        tuple((name, *snapshot_value(value, path)) for name, value in annotations),
        tuple(
            (name, None if related is None else _snapshot(related, path))
            for name, related in sorted(
                cast("dict[str, Model | None]", obj._state.fields_cache).items()
            )
        )
        + tuple(
            (name, (PREFETCHED, _prefetched(queryset, path)))
            for name, queryset in sorted(getattr(obj, "_prefetched_objects_cache", {}).items())
        ),
    )


def _prefetched(queryset: Any, path: frozenset[int]) -> tuple[Snapshot, ...] | None:
    rows = queryset._result_cache  # read, never evaluated
    return None if rows is None else tuple(_snapshot(row, path) for row in rows)


def annotation_names(instance_snapshot: Snapshot) -> tuple[str, ...]:
    """Names of the annotations captured in a ``snapshot()`` of one instance, sorted."""
    return tuple(name for name, _type, _value in instance_snapshot[2])


def field_snapshot(
    instance_snapshot: Snapshot, attname: str, *related_path: str
) -> tuple[str, Any]:
    """``(type name, value)`` recorded for concrete field ``attname`` in a ``snapshot()``.

    ``related_path`` first walks cached relations as ``related_snapshot`` does; the relation
    must be a loaded object: ``LookupError`` if it was loaded as None or the path ends on a
    ``("<ref>", ...)`` back-reference; ``KeyError`` for a relation that was not loaded (from
    ``related_snapshot``) or an unknown field.
    """
    target = related_snapshot(instance_snapshot, *related_path)
    if target is None:
        raise LookupError(f"relation {related_path} was loaded as None")
    if target[0] == "<ref>":
        raise LookupError(f"relation {related_path} is a back-reference marker")
    for name, type_name, value in target[1]:
        if name == attname:
            return type_name, value
    raise KeyError(attname)


def snapshot_row(row: Any) -> Snapshot:
    if isinstance(row, Model):
        return snapshot(row)
    if isinstance(row, dict):
        return ("dict", tuple((k, *snapshot_value(v)) for k, v in row.items()))
    return ("value", snapshot_value(row))


def snapshot_result(result: Any) -> Snapshot:
    """Snapshot whatever an evaluation returned (list of rows, one instance, scalar, None)."""
    if isinstance(result, list):
        return ("list", tuple(snapshot_row(r) for r in result))
    return ("single", snapshot_row(result))


def related_snapshot(instance_snapshot: Snapshot, *path: str) -> Snapshot | None:
    """The snapshot cached under relation ``path`` (``("author", "publisher")`` walks two levels).

    ``None`` when a relation on the path was loaded as None; ``KeyError`` when one was not loaded.
    A ``("<ref>", ...)`` back-reference marker can be returned but not walked into
    (``LookupError``).
    """
    current: Snapshot | None = instance_snapshot
    for name in path:
        if current is None:
            return None
        if current[0] == "<ref>":
            raise LookupError(f"cannot walk into the back-reference at {name!r}")
        current = dict(current[3])[name]
    return current

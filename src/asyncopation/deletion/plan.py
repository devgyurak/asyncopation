"""The immutable deletion plan between the collect and the delete core (ADR-0013 Decision 2)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

__all__ = ["DeletionPlan", "FieldUpdate", "ModelDeletion"]


@dataclass(frozen=True, slots=True)
class ModelDeletion:
    """The collected instances of one model, pk ascending, and their pks (read in the collect
    phase, so the delete core never reads model attributes)."""

    model: Any
    instances: tuple[Any, ...]
    pks: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class FieldUpdate:
    """One ``(field, value)`` entry of ``Collector.field_updates``: the lazy QuerySets combined with
    ``reduce(or_)`` (``queryset``, updated with ``QuerySet.update``), and the evaluated objects'
    ``model`` and ``pks`` (updated with ``UpdateQuery.update_batch``)."""

    field: Any
    value: Any
    queryset: Any
    model: Any
    pks: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class DeletionPlan:
    """What ``Collector.collect`` decided, for ``Collector.delete`` to execute.

    Shallow-frozen: the instances are the caller's (their pks become ``None`` after the delete).
    ``data`` is in ``Collector.sort()`` order and keeps models without instances, as Django's
    ``data`` does (they count in its single-object fast-path test).
    """

    using: str
    origin: Any
    data: tuple[ModelDeletion, ...]
    fast_deletes: tuple[Any, ...]
    field_updates: tuple[FieldUpdate, ...]
    dependencies: Mapping[Any, frozenset[Any]]

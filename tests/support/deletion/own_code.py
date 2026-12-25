"""Models whose deletion runs code of the project (ADR-0023): ``SET(function)``, a function as the default of a
``SET_DEFAULT`` field and ``on_delete`` handlers. One pair of models per function, in the private registry; the
collect core and Django's ``Collector`` collect them alike."""

from __future__ import annotations

from typing import Any

from django.db import models
from django.db.models import CASCADE, PROTECT, RESTRICT, SET, SET_DEFAULT, SET_NULL

from asyncopation import async_version_of
from tests.support.deletion.models import _Labelled

ROWS = (1, 2, 3)
"""The pks of each referring model's rows: 1 and 2 refer to target 1, 3 to target 2."""


def _pair(name: str, on_delete: Any, **options: Any) -> tuple[Any, Any]:
    """``<name>Target`` and ``<name>``, which refers to it."""
    module = {"__module__": __name__}
    target = type(f"{name}Target", (_Labelled,), dict(module))
    options = {"null": True, "related_name": "children", **options}
    fields = {
        "target": models.ForeignKey(target, on_delete=on_delete, **options),
        "note": models.CharField(max_length=10),
    }
    return target, type(name, (_Labelled,), {**module, **fields})


# -- values ------------------------------------------------------------------------------------------------
def sentinel() -> int:
    return 2


def default_key() -> int:
    return 2


def default_object() -> Any:
    return DefaultObjectTarget(pk=2)


# -- handlers ----------------------------------------------------------------------------------------------
def cascade(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    CASCADE(collector, field, sub_objs, using)


def protect(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    PROTECT(collector, field, sub_objs, using)


def restrict(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    RESTRICT(collector, field, sub_objs, using)


def split(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    """Deletes the first row and sets the others to NULL; reads a field no relation refers to."""
    rows = sorted(sub_objs, key=lambda row: (row.note, row.pk))
    collector.collect(rows[:1], field.remote_field.model, True, source_attr=field.name)
    collector.add_field_update(field, None, rows[1:])
    collector.add_dependency(field.remote_field.model, field.model)


def set_null_lazily(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    SET_NULL(collector, field, sub_objs, using)


set_null_lazily.lazy_sub_objs = True  # ty: ignore[unresolved-attribute]


def collect_and_protect(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    """Django has collected the rows when the error comes."""
    collector.collect(sub_objs, field.remote_field.model, True)
    PROTECT(collector, field, sub_objs, using)


SetCallableTarget, SetCallable = _pair("OwnSetCallable", SET(sentinel))
DefaultKeyTarget, DefaultKey = _pair("OwnDefaultKey", SET_DEFAULT, default=default_key)
DefaultObjectTarget, DefaultObject = _pair("OwnDefaultObject", SET_DEFAULT, default=default_object)
CascadeTarget, Cascade = _pair("OwnCascade", cascade)
ProtectTarget, Protect = _pair("OwnProtect", protect)
RestrictTarget, Restrict = _pair("OwnRestrict", restrict)
SplitTarget, Split = _pair("OwnSplit", split)
LazyTarget, Lazy = _pair("OwnLazy", set_null_lazily)
CollectProtectTarget, CollectProtect = _pair("OwnCollectProtect", collect_and_protect)

PAIRS: dict[str, tuple[Any, Any]] = {
    "own-set-callable": (SetCallableTarget, SetCallable),
    "own-default-key": (DefaultKeyTarget, DefaultKey),
    "own-default-object": (DefaultObjectTarget, DefaultObject),
    "own-cascade": (CascadeTarget, Cascade),
    "own-protect": (ProtectTarget, Protect),
    "own-restrict": (RestrictTarget, Restrict),
    "own-split": (SplitTarget, Split),
    "own-lazy": (LazyTarget, Lazy),
    "own-collect-protect": (CollectProtectTarget, CollectProtect),
}
RAISING = ["own-collect-protect", "own-protect", "own-restrict"]
"""The cases that end in Django's ``ProtectedError`` or ``RestrictedError``."""


def rows() -> list[Any]:
    """Two targets per pair and the rows that refer to them."""
    found: list[Any] = []
    for target, referrer in PAIRS.values():
        found += [target(pk=1), target(pk=2)]
        found += [
            referrer(pk=pk, target_id=owner, note=note)
            for pk, owner, note in zip(ROWS, (1, 1, 2), "bac", strict=True)
        ]
    return found


# -- declared async versions ---------------------------------------------------------------------------------
CALLS: list[Any] = []
"""What the async versions below were called with."""


def blocking() -> int:
    """Stands for a function that queries: it must not be called when its async version is declared."""
    raise AssertionError("the synchronous function was called")


def blocking_handler(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    raise AssertionError("the synchronous handler was called")


@async_version_of(blocking)
async def ablocking() -> int:
    CALLS.append("ablocking")
    return 2


@async_version_of(blocking_handler)
async def ablocking_handler(collector: Any, field: Any, sub_objs: Any, using: str) -> None:
    CALLS.append(("ablocking_handler", field.name, [row.pk for row in sub_objs], using))
    collector.add_field_update(field, 2, sub_objs)


VersionedSetTarget, VersionedSet = _pair("OwnVersionedSet", SET(blocking))
VersionedDefaultTarget, VersionedDefault = _pair(
    "OwnVersionedDefault", SET_DEFAULT, default=blocking
)
VersionedHandlerTarget, VersionedHandler = _pair("OwnVersionedHandler", blocking_handler)
VERSIONED: dict[str, tuple[Any, Any]] = {
    "set": (VersionedSetTarget, VersionedSet),
    "default": (VersionedDefaultTarget, VersionedDefault),
    "handler": (VersionedHandlerTarget, VersionedHandler),
}


def versioned_rows() -> list[Any]:
    return [
        row
        for target, referrer in VERSIONED.values()
        for row in (target(pk=1), target(pk=2), referrer(pk=1, target_id=1, note="a"))
    ]

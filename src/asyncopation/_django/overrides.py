"""Which code of its own a model has for ``save``, ``delete`` and ``refresh_from_db`` (ADR-0014 Decision 2,
ADR-0013 Decision 1, ADR-0019).

``AsyncModel``'s own methods are ours, not the model's. A class that derives from it says so with
:data:`ASYNC_MODEL`: an ``async def`` method it defines ends in ``AsyncModel``'s, never in Django's thread hop.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.db.models import Model

__all__ = ["ASYNC_MODEL", "Own", "is_async_model", "nearest", "refuse_bypassed", "refuse_own"]

ASYNC_MODEL = "_asyncopation_async_model"
_DJANGO_S = {
    name: vars(Model)[name]
    for sync in ("save", "delete", "refresh_from_db")
    for name in (sync, f"a{sync}")
}


@dataclass(frozen=True, slots=True)
class Own:
    """What a class of a model's MRO defines, and the position of that class."""

    position: int
    klass: type
    value: Any


def is_async_model(klass: type) -> bool:
    """Whether ``klass`` derives from ``AsyncModel``."""
    return getattr(klass, ASYNC_MODEL, False)


def _is_the_mixin(klass: type) -> bool:
    return ASYNC_MODEL in vars(klass)


def nearest(model: Any, name: str, *, behind_the_mixin: bool = False) -> Own | None:
    """The first class of ``model``'s MRO (of the part after ``AsyncModel``) that defines ``name`` itself:
    Django's own method and ``AsyncModel``'s do not count."""
    behind = not behind_the_mixin
    for position, klass in enumerate(model.__mro__):
        if _is_the_mixin(klass):
            behind = True
            continue
        value = vars(klass).get(name)
        if behind and value is not None and value is not _DJANGO_S[name]:
            return Own(position, klass, value)
    return None


def refuse_own(model: Any, sync: str, advice: str) -> None:
    """``NotImplementedError`` when the model overrides ``sync()`` or its ``a``-twin, which the port of
    Django's method would bypass."""
    for name in (sync, f"a{sync}"):
        if nearest(model, name) is not None:
            raise NotImplementedError(
                f"a{sync}() of a {model.__name__}: the model overrides {name}(), which"
                f" asyncopation's port of Django's Model.{sync} would bypass; {advice}"
            )


def refuse_bypassed(model: Any, sync: str) -> None:
    """``NotImplementedError`` when ``AsyncModel.a<sync>()`` would leave out code of the model: its own
    ``sync()`` without an ``a<sync>()`` at least as near, or an ``a<sync>()`` of a class behind the mixin."""
    twin = f"a{sync}"
    behind = nearest(model, twin, behind_the_mixin=True)
    if behind is not None:
        raise NotImplementedError(
            f"{twin}() of a {model.__name__}: {behind.klass.__name__}, which does not derive from"
            f" AsyncModel, overrides {twin}(), and asyncopation does not skip it; derive it from AsyncModel"
        )
    own, own_twin = nearest(model, sync), nearest(model, twin)
    if own is None:
        return
    if own_twin is None or own.position < own_twin.position or not is_async_model(own_twin.klass):
        raise NotImplementedError(
            f"{twin}() of a {model.__name__}: the model overrides {sync}(), which asyncopation cannot run"
            f" on the event loop, and asyncopation does not skip it; define `async def {twin}(self, ...)` in"
            f" {own.klass.__name__}, which calls `await super().{twin}(...)` for the base implementation"
        )

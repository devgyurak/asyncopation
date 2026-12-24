"""Which code of its own a model has for ``save``, ``delete`` and ``refresh_from_db`` (ADR-0014 Decision 2,
ADR-0013 Decision 1, ADR-0019).

``AsyncModel``'s own methods are ours, not the model's. A class that derives from it says so with
:data:`ASYNC_MODEL`: an ``async def`` method it defines ends in ``AsyncModel``'s, never in Django's thread hop.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.db.models import Model

__all__ = [
    "ASYNC_MODEL",
    "Own",
    "bypassed",
    "is_async_model",
    "nearest",
    "refuse_bypassed",
    "refuse_own",
]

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
    """The first class of ``model``'s MRO (of the part after ``AsyncModel``) that defines ``name`` itself.
    ``AsyncModel``'s method does not count; behind Django's own nothing runs."""
    behind = not behind_the_mixin
    for position, klass in enumerate(model.__mro__):
        if _is_the_mixin(klass):
            behind = True
            continue
        value = vars(klass).get(name)
        if not behind or value is None:
            continue
        return None if value is _DJANGO_S[name] else Own(position, klass, value)
    return None


def bypassed(
    model: Any,
    sync: str,
    *,
    stands_for_all: Callable[[Any], bool] = lambda twin: False,
    is_ported: Callable[[Any], bool] = lambda own: False,
) -> Own | None:
    """The nearest override of ``sync()`` that no ``a<sync>()`` stands for: ``super().a<sync>()`` would pass it
    without a word. An ``async def`` method stands for one override, of its own class or of one that class derives
    from: a mixin beside the override knows nothing of it."""
    free: list[type] = []
    for position, klass in enumerate(model.__mro__):
        twin, own = vars(klass).get(f"a{sync}"), vars(klass).get(sync)
        if own is _DJANGO_S[sync]:
            return None
        if twin is not None and not _is_the_mixin(klass):
            if stands_for_all(twin):
                return None
            if is_async_model(klass):
                free.append(klass)
        if own is not None and not is_ported(own):
            if not any(issubclass(known, klass) for known in free):
                return Own(position, klass, own)
            free.clear()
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
    """``NotImplementedError`` when ``AsyncModel.a<sync>()`` would leave out code of the model: a
    ``sync()`` without an ``a<sync>()`` that stands for it, or an ``a<sync>()`` of a class behind the mixin."""
    twin = f"a{sync}"
    behind = nearest(model, twin, behind_the_mixin=True)
    if behind is not None:
        raise NotImplementedError(
            f"{twin}() of a {model.__name__}: {behind.klass.__name__}, which does not derive from"
            f" AsyncModel, overrides {twin}(), and asyncopation does not skip it; derive it from AsyncModel"
        )
    own = bypassed(model, sync)
    if own is None:
        return
    name = own.klass.__name__
    if twin in vars(own.klass):
        advice = f"derive {name} from AsyncModel, so that its {twin}() counts"
    else:
        advice = (
            f"define `async def {twin}(self, ...)` in {name}, which calls `await super().{twin}(...)` for the"
            " base implementation"
        )
    raise NotImplementedError(
        f"{twin}() of a {model.__name__}: {name} overrides {sync}(), which asyncopation cannot run on the event"
        f" loop, and asyncopation does not skip it; {advice}"
    )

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

from asyncopation._django.versions import (
    Caller,
    Place,
    caller_of,
    is_marked,
    next_version,
    place_of,
)

__all__ = [
    "ASYNC_MODEL",
    "Own",
    "bypassed",
    "is_async_model",
    "nearest",
    "next_behind_the_mixin",
    "next_twin",
    "own_twin",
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
    """What a class of a model's MRO defines, and the position of that class. ``value`` is ``None`` when the class
    switches the method off (``delete = None``): Django's call of it raises, so ours must not run."""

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
        if not behind or name not in vars(klass):
            continue
        value = vars(klass)[name]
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
    from: a mixin beside the override knows nothing of it. Django's own ``a<sync>`` stands for none."""
    free: list[type] = []
    for position, klass in enumerate(model.__mro__):
        twin, own = vars(klass).get(f"a{sync}"), vars(klass).get(sync)
        if own is _DJANGO_S[sync]:
            return None
        if twin not in (None, _DJANGO_S[f"a{sync}"]) and not _is_the_mixin(klass):
            if stands_for_all(twin):
                return None
            if is_async_model(klass) or is_marked(twin):
                free.append(klass)
        if sync in vars(klass) and not is_ported(own):
            # Every twin that could be the one of this override is spent: which of them it is, nobody can tell.
            left = [known for known in free if not issubclass(known, klass)]
            if left == free:
                return Own(position, klass, own)
            free = left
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


def own_twin(model: Any, sync: str, what: str) -> bool:
    """Whether ``what`` on a ``model`` instance is the work of the model's own ``a<sync>()`` (ADR-0023 Decision
    3). ``NotImplementedError`` when the model has code of its own that would be skipped."""
    own, twin = nearest(model, sync), nearest(model, f"a{sync}")
    if twin is None:
        if own is None:
            return False
        problem = f"overrides {sync}(), which asyncopation cannot run on the event loop"
    elif not (is_marked(twin.value) or is_async_model(twin.klass)):
        problem = f"defines an a{sync}() that is not marked with `@asyncopation.async_override`"
    elif own is not None and own.position < twin.position:
        problem = f"overrides {sync}() below the class whose a{sync}() it inherits"
    else:
        return True
    raise NotImplementedError(
        f"{what} of a {model.__name__}: the model {problem}, and asyncopation does not skip it; define"
        f" `async def a{sync}(self, ...)` on the model, decorated with `@asyncopation.async_override`, that calls"
        f" `await asyncopation.a{sync}_base(self, ...)` for the base implementation"
    )


def next_twin(
    model: Any, sync: str, caller: Caller, *, is_ported: Callable[[Any], bool] = lambda own: False
) -> type | None:
    """The class whose ``super().a<sync>()`` is the version that ``a<sync>_base()`` goes on with; None: it is the
    base implementation's turn (see :func:`asyncopation._django.versions.next_version`)."""
    what = f"a{sync}_base()"
    place = place_of(model.__mro__, sync, caller, what)
    return _next(model, sync, what, place, is_ported)


def next_behind_the_mixin(
    model: Any, sync: str, frame: Any, *, is_ported: Callable[[Any], bool] = lambda own: False
) -> bool:
    """Whether ``AsyncModel.a<sync>()``, called in ``frame``, hands over to a version of a class behind it. The
    refusals are those of ``a<sync>_base()``. Without an ``a<sync>()`` in front of the mixin it is the method of the
    model itself that is called, wherever the call stands."""
    classes, what = model.__mro__, f"a{sync}()"
    # 0: `AsyncModel.adelete(obj)` of a model that does not derive from it
    mixin = next((at for at, klass in enumerate(classes) if _is_the_mixin(klass)), 0)
    front = [at for at, klass in enumerate(classes[:mixin]) if f"a{sync}" in vars(klass)]
    place = Place(-1)
    if front:
        # `super()` arrives here from the last of them, or from a class between that and the mixin.
        within = range(front[-1], mixin)
        found = place_of(classes, sync, caller_of(frame, classes), what, within=within)
        place = found or Place(front[-1])
    return _next(model, sync, what, place, is_ported) is not None


def _next(
    model: Any, sync: str, what: str, place: Place | None, is_ported: Callable[[Any], bool]
) -> type | None:
    return next_version(
        model.__mro__,
        sync,
        lambda value, name: value is _DJANGO_S[name],
        what,
        place,
        ignored=_is_the_mixin,
        counts=lambda klass, twin: is_marked(twin) or is_async_model(klass),
        is_ported=is_ported,
        # ADR-0014 Decision 2: a `save()` of another package has no other way out.
        stands_for_all=lambda twin: sync == "save" and is_marked(twin),
        advice=lambda klass: _advice(model, sync, klass),
        unmarked="does not derive from AsyncModel and is not marked with `@asyncopation.async_override`",
    )


def _advice(model: Any, sync: str, klass: type) -> str:
    twin = f"a{sync}"
    if vars(klass).get(twin) not in (None, _DJANGO_S[twin]):
        return f"derive {klass.__name__} from AsyncModel, so that its {twin}() counts"
    base = (
        f"await super().{twin}(...)"
        if is_async_model(model)
        else f"await asyncopation.{twin}_base(self, ...)"
    )
    marked = "" if is_async_model(model) else ", decorated with `@asyncopation.async_override`"
    return (
        f"define `async def {twin}(self, ...)` in {klass.__name__}{marked}, which calls `{base}` for the base"
        " implementation"
    )


def refuse_bypassed(model: Any, sync: str) -> None:
    """``NotImplementedError`` when the base implementation would leave out code of the model: a ``sync()``
    without an ``a<sync>()`` that stands for it, or an unmarked ``a<sync>()`` of a class behind the mixin."""
    twin = f"a{sync}"
    behind = nearest(model, twin, behind_the_mixin=True)
    if behind is not None and not is_marked(behind.value):
        raise NotImplementedError(
            f"{twin}() of a {model.__name__}: {behind.klass.__name__}, which does not derive from"
            f" AsyncModel, overrides {twin}(), and asyncopation does not skip it; derive it from AsyncModel or"
            " mark the method with `@asyncopation.async_override`"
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
